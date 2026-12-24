"""One count for every surface (docs/outreach-numbers.md): the Campaigns page, MCP, the daily
post and the weekly update say the same number for the same question.

One made-up project holds every case that once made two of them disagree: someone removed,
someone moved, a merged person, an acceptance read a week late, requests outside a campaign,
messages by hand, an inbox Tin couldn't read. Real migrations and SQL in a disposable database.
"""

from __future__ import annotations

import ast
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from test_campaign_run import AFTER, REQUEST, Cloud, a_run, campaign, join, work
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_leads import event, lead
from test_linkedin_engagers import fixture, member

from tin_lite import campaign_run as cr
from tin_lite import campaigns, weekly_update_pack
from tin_lite import linkedin_requests as requests
from tin_lite import outreach_numbers as numbers
from tin_lite import people_records as records
from tin_lite.leads import Leads
from tin_lite.people_service import People

pytestmark = pytest.mark.asyncio

SRC = Path(__file__).resolve().parents[1] / "src" / "tin_lite"
MIGRATION = (SRC.parents[1] / "migrations/129_linkedin_request_accepted_at.sql").read_text()
NOW = datetime.now(UTC)


def ago(days: float) -> datetime:
    return NOW - timedelta(days=days)


async def asked(f, person, at, *, cid=None, accepted=None, noticed=None, status=None) -> UUID:
    """A request that went out at `at`; `accepted` is LinkedIn's date, `noticed` Tin's."""

    batch, request = uuid4(), uuid4()
    await f.db.pool.execute(
        "INSERT INTO linkedin_request_batches (id, project_id, member, status, campaign_id) "
        "VALUES ($1, $2, $3, 'approved', $4)",
        batch,
        f.project.id,
        USER,
        cid,
    )
    status = status or ("accepted" if accepted or noticed else "sent")
    await f.db.pool.execute(
        "INSERT INTO linkedin_requests (id, project_id, batch_id, record_id, member, target, "
        "status, queued_at, attempted_at, sent_at, settled_at, accepted_at, note) "
        "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $8, $8, $9, $10, 'Hi, glad to connect.')",
        request,
        f.project.id,
        batch,
        person,
        USER,
        f"ACo{uuid4().hex}",
        status,
        at,
        noticed or accepted or (NOW if status == "not_pending" else None),
        accepted,
    )
    return request


async def said(f, index: int, *messages) -> None:
    """The sender's thread with Person `index`: ("in" or "out", when, words)."""

    await f.db.pool.execute(
        "INSERT INTO linkedin_inbox_conversations (project_id, member, conversation_id, url, "
        "participants, last_activity_at) VALUES ($1, $2, $3, 'https://x', $4::jsonb, $5) "
        "ON CONFLICT DO NOTHING",
        f.project.id,
        USER,
        f"t{index}",
        json.dumps([{"member": member(index), "slug": f"person-{index}"}]),
        NOW,
    )
    for way, at, body in messages:
        await f.db.pool.execute(
            "INSERT INTO linkedin_inbox_messages (project_id, member, conversation_id, "
            "message_id, created_at, direction, body) VALUES ($1, $2, $3, $4, $5, $6, $7)",
            f.project.id,
            USER,
            f"t{index}",
            uuid4().hex,
            at,
            "inbound" if way == "in" else "outbound",
            body,
        )


async def period(f, since, until):
    async with f.db.pool.acquire() as conn:
        reached = await numbers.contacts(conn, f.project.id)
        written = await numbers.messages(conn, f.project.id, since, until)
    return numbers.period(reached, written, since, until)


async def lines(f, *ids):
    async with f.db.pool.acquire() as conn:
        found = await numbers.of_campaigns(conn, f.project.id, list(ids), NOW)
    return [found[i] for i in ids]


async def made_up(f) -> dict:
    """Two campaigns and everything that once made two counts of them disagree."""

    founders = await campaign(f, "Founders", [REQUEST, AFTER])
    heads = await campaign(f, "Heads of hiring", [REQUEST, AFTER])
    people = [await lead(f, n, fit=87) for n in range(1, 9)]
    stays, removed, moved, late, waits, never, outside, by_hand = people
    await join(f, founders, stays, removed, moved, late, waits)
    await asked(f, stays, ago(20), cid=founders, accepted=ago(18))
    await asked(f, removed, ago(20), cid=founders, accepted=ago(15))
    await asked(f, moved, ago(20), cid=founders)
    # LinkedIn says nine days ago; Tin only read it yesterday.
    await asked(f, late, ago(20), cid=founders, accepted=ago(9), noticed=ago(1))
    await asked(f, waits, ago(2), cid=founders)
    await asked(f, outside, ago(3))
    await asked(f, by_hand, ago(12), accepted=ago(3))
    async with f.db.pool.acquire() as conn:
        await campaigns.leave(conn, f.project.id, [removed], "removed_by_member")
    await join(f, heads, never)
    await f.db.pool.execute(
        "UPDATE campaign_enrollments SET ended_at = now(), end_reason = 'moved' "
        "WHERE record_id = $1",
        moved,
    )
    await f.db.pool.execute(
        "INSERT INTO campaign_enrollments (id, project_id, record_id, campaign_id, "
        "enrolled_by_kind, enrolled_by, reason) VALUES ($1, $2, $3, $4, 'member', $5, '')",
        uuid4(),
        f.project.id,
        moved,
        heads,
        USER,
    )
    # Taken out before anything went to them: in neither campaign's count.
    async with f.db.pool.acquire() as conn:
        await campaigns.leave(conn, f.project.id, [never], "removed_by_member")
    await said(
        f,
        1,
        ("in", ago(18), "Hi,  glad to connect."),  # the request's note, as LinkedIn shows it
        ("out", ago(2.2), "Do you have time this week?"),
        ("out", ago(2.1), "Thursday?"),
    )
    await said(f, 2, ("in", ago(14), "Thanks, tell me more."))
    await said(f, 8, ("out", ago(2.5), "Good to meet you."), ("in", ago(2.4), "Likewise!"))
    # Asked outside a campaign two months ago: two connections talking by now.
    old = await lead(f, 31)
    await asked(f, old, ago(60), accepted=ago(58))
    await said(f, 31, ("out", ago(2), "Long time!"))
    # Someone Tin never asked: the sender's own business.
    await lead(f, 30)
    await said(f, 30, ("out", ago(2), "Lunch?"), ("in", ago(2), "Sure."))
    return {"founders": founders, "heads": heads, "people": people}


async def test_what_was_sent_stays_counted_wherever_the_person_goes(collection_db):
    f = await fixture(collection_db)
    made = await made_up(f)
    founders, heads = await lines(f, made["founders"], made["heads"])
    # Five asked: the one removed and the one moved are still two of them.
    assert (founders["people"], founders["sent"], founders["accepted"]) == (5, 5, 3)
    # Of the four asked a week ago or earlier. The one asked two days ago can't have answered.
    assert founders["acceptance"] == {"rate": 0.75, "count": 3, "of": 4}
    assert numbers.acceptance_words(founders) == "75% (3 of 4)"
    # The note LinkedIn shows as theirs is no reply; what the removed person wrote is one.
    assert (founders["replied"], founders["reply"]["of"]) == (1, 3)
    assert (heads["people"], heads["sent"], heads["accepted"]) == (1, 0, None)
    assert numbers.acceptance_words(heads) == "–"


async def test_every_surface_says_the_same_number(collection_db, monkeypatch):
    f = await fixture(collection_db)
    made = await made_up(f)
    ids = {str(made["founders"]): "Founders", str(made["heads"]): "Heads of hiring"}
    service = Leads(database=f.db, storage=f.storage)

    counted = dict(zip(ids, await lines(f, *map(UUID, ids)), strict=True))
    listed = {str(c["id"]): c for c in (await service.campaigns(f.project.id, USER))["campaigns"]}
    keys = ("people", "sent", "accepted", "acceptance", "replied")
    for cid, line in counted.items():
        page = await service.campaign(f.project.id, UUID(cid), USER)
        assert [listed[cid][k] for k in keys] == [page[k] for k in keys] == [line[k] for k in keys]
        assert len(page["leads"]) == line["people"]  # the number opens to its names
    # Why someone the list still names isn't in it any more.
    page = await service.campaign(f.project.id, made["founders"], USER)
    assert {p["name"]: p["left"] for p in page["leads"] if p["left"]} == {
        "Person 2": "Removed",
        "Person 3": "In another campaign",
    }

    async with f.db.pool.acquire() as conn:
        reached = await numbers.contacts(conn, f.project.id)
        named = await campaigns.listed(conn, f.project.id)
        assert await numbers.disagreements(conn, f.project.id, NOW) == []
    # The daily post's table is the page's line, and its rows add up to the total.
    table = {row[0]: row[1:] for row in cr.table_rows(named, reached, NOW)}
    assert table["Founders"][:3] == ["5", "3", "75% (3 of 4)"]
    assert table["Outside a campaign"][0] == "3" and table["Total"][0] == "8"
    # And requests by tag use the same rate.
    results = await People(database=f.db, storage=f.storage).request_results(f.project.id, USER)
    group = results["groups"][-1]
    assert (group["went_out"], group["accepted"]) == (8, 5)
    assert group["acceptance"] == numbers.standing(reached, NOW)["acceptance"]


async def test_a_day_counts_what_happened_that_day(collection_db):
    f = await fixture(collection_db)
    await made_up(f)
    # Three days: two requests, one of them outside a campaign; one acceptance, the late one
    # counted nine days back; two people written to by hand, one of them twice.
    assert await period(f, ago(3.5), NOW) == {
        "sent": 2,
        "sent_outside_campaigns": 1,
        "accepted": 1,
        "messaged_by_tin": 0,
        "messaged_by_hand": 2,
        "replied": 1,
    }
    assert (await period(f, ago(10), ago(8)))["accepted"] == 1
    assert (await period(f, ago(2), NOW))["accepted"] == 0


async def test_one_reply_answers_one_campaign(collection_db):
    f = await fixture(collection_db)
    first = await campaign(f, "Founders", [REQUEST])
    second = await campaign(f, "Connections", [AFTER])
    person = await lead(f, 1)
    await join(f, first, person)
    await asked(f, person, ago(20), cid=first, accepted=ago(18))
    async with f.db.pool.acquire() as conn:
        await records.set_relationship(conn, f.project.id, person, USER, "connected", set_by="t")
    assert set((await join(f, second, person)).values()) == {"enrolled"}
    enrollment = await f.db.pool.fetchval(
        "SELECT id FROM campaign_enrollments WHERE campaign_id = $1", second
    )
    await f.db.pool.execute(
        "UPDATE campaign_enrollments SET ended_at = $2 WHERE campaign_id = $1", first, ago(9)
    )
    await f.db.pool.execute(
        "INSERT INTO linkedin_messages (id, project_id, run_id, member, position, profile, "
        "digest, status, attempted_at, sent_at, campaign_id, enrollment_id, step, body) "
        "VALUES ($1, $2, $3, $4, 0, $5, $6, 'sent', $7, $7, $8, $9, 1, 'Hiring this year?')",
        uuid4(),
        f.project.id,
        UUID(await a_run(f)),
        USER,
        member(1),
        "0" * 64,
        ago(8),
        second,
        enrollment,
    )
    # Tin's own message is Tin's, in the inbox too; then they answer it.
    await said(f, 1, ("out", ago(8), "Hiring  this year?"), ("in", ago(7), "Yes, a lot."))
    one, two = await lines(f, first, second)
    assert (one["replied"], two["replied"]) == (0, 1)
    day = await period(f, ago(8.5), NOW)
    assert (day["replied"], day["messaged_by_tin"], day["messaged_by_hand"]) == (1, 1, 0)
    async with f.db.pool.acquire() as conn:
        rows = await campaigns.people_of(conn, f.project.id, [first, second])
        assert await numbers.disagreements(conn, f.project.id, NOW) == []
        everyone = numbers.standing(await numbers.contacts(conn, f.project.id), NOW)
    assert {r["campaign_id"]: r["state"] for r in rows} == {first: "sent", second: "replied"}
    assert (everyone["sent"], everyone["replied"]) == (2, 1)


async def test_new_requests_never_lower_the_rate(collection_db):
    f = await fixture(collection_db)
    cid = await campaign(f, "Founders", [REQUEST])
    for n in range(1, 6):
        person = await lead(f, n)
        await join(f, cid, person)
        await asked(f, person, ago(10), cid=cid, accepted=ago(8) if n < 3 else None)
    before = (await lines(f, cid))[0]
    for n in range(6, 10):
        person = await lead(f, n)
        await join(f, cid, person)
        await asked(f, person, ago(1), cid=cid)
    after = (await lines(f, cid))[0]
    assert before["acceptance"] == after["acceptance"] == {"rate": 0.4, "count": 2, "of": 5}
    assert (before["sent"], after["sent"]) == (5, 9)
    # A campaign that only just started has no rate yet, and says so.
    fresh = await campaign(f, "New", [REQUEST])
    person = await lead(f, 20)
    await join(f, fresh, person)
    await asked(f, person, ago(1), cid=fresh)
    assert numbers.acceptance_words((await lines(f, fresh))[0]) == "too early"


async def test_two_records_of_one_person_are_one_person(collection_db):
    f = await fixture(collection_db)
    cid = await campaign(f, "Founders", [REQUEST])
    known, double = await lead(f, 1, fit=87), await lead(f, 2, fit=87)
    await join(f, cid, double)
    await asked(f, double, ago(10), cid=cid, accepted=ago(9))
    await event(f, double, "accepted", days=9)
    await event(f, known, "viewed", days=4)
    async with f.db.pool.acquire() as conn:
        both = {"linkedin_member": member(1), "linkedin_slug": "person-2"}
        assert await records.upsert_person(conn, f.project.id, both, source="test") == known
    line = (await lines(f, cid))[0]
    assert (line["people"], line["sent"], line["accepted"]) == (1, 1, 1)
    async with f.db.pool.acquire() as conn:
        leads = await numbers.leads(conn, f.project.id)
        assert await numbers.disagreements(conn, f.project.id, NOW) == []
    # The view of one record and the accept of the other are one person's two signs.
    assert [(row["person"], row["kind"]) for row in leads] == [(known, "viewed")]


async def test_someone_is_a_lead_once(collection_db):
    f = await fixture(collection_db)
    # It takes a good fit and two signs, or one that says more, such as a second visit.
    unrated, viewer, poor, company = [
        await lead(f, n, fit=fit) for n, fit in ((1, None), (2, 74), (3, 45), (4, 87))
    ]
    accepter = await lead(f, 5, fit=87)
    await asked(f, accepter, ago(20), accepted=ago(16))
    await event(f, accepter, "accepted", days=16)
    await event(f, unrated, "accepted", days=16)
    await event(f, unrated, "visited", days=2)
    await event(f, viewer, "viewed", days=12)
    await event(f, viewer, "viewed", days=1)
    await event(f, viewer, "visited", days=1)
    await event(f, poor, "viewed", days=1)
    await event(f, poor, "accepted", days=1)
    # A visit Tin only matched to a company is one sign, not a visit of theirs.
    await event(f, company, "visited", days=1, detail={"source": records.COMPANY_VISIT})
    async with f.db.pool.acquire() as conn:
        found = await numbers.leads(conn, f.project.id)
    assert [(row["person"], row["kind"]) for row in found] == [
        (viewer, "visited"),
    ]


async def test_what_tin_could_not_read_is_not_zero(collection_db):
    f = await fixture(collection_db)
    async with f.db.pool.acquire() as conn:
        # Nothing waits for an answer: there is nothing to read, so 0 accepted is known.
        read = await numbers.reads(conn, f.project.id, USER)
        assert read["accepts"] >= NOW and read["inbox"] is None
    person = await lead(f, 1)
    await asked(f, person, ago(3))
    async with f.db.pool.acquire() as conn:
        assert (await numbers.reads(conn, f.project.id, USER))["accepts"] is None
        # Three weeks unanswered: Tin has stopped reading for it, so nothing is left to know.
        await conn.execute("UPDATE linkedin_requests SET attempted_at = $1", ago(40))
        assert (await numbers.reads(conn, f.project.id, USER))["accepts"] >= NOW
    assert numbers.measured(0, None, NOW) is None
    assert numbers.measured(0, ago(1), NOW) is None
    assert numbers.measured(0, NOW, ago(1)) == 0
    assert numbers.measured(2, None, NOW) == 2
    counts = {"sent": 1, "accepted": None, "messaged_by_tin": 0, "messaged_by_hand": 0}
    line = cr.day_line("Mon Dec 14", {**counts, "replied": None})
    assert line == (
        "Mon Dec 14: 1 connection request sent, acceptances not measured, replies not measured."
    )
    full = {"sent": 10, "sent_outside_campaigns": 2, "accepted": 0, "messaged_by_tin": 1}
    assert cr.day_line("Fri Dec 11", {**full, "messaged_by_hand": 10, "replied": 1}) == (
        "Fri Dec 11: 10 connection requests sent (2 outside a campaign), 0 accepted, "
        "1 person messaged by Tin, 10 people messaged by hand, 1 wrote back."
    )


async def test_a_post_covers_the_days_since_the_last_one():
    zone = ZoneInfo("Europe/London")
    monday = datetime(2026, 12, 21, 14, tzinfo=UTC)

    def days(last):
        return cr.days_words(*cr.report_days(last, monday, zone))

    assert days(datetime(2026, 12, 18, 14, tzinfo=UTC)) == "Fri Dec 18 to Sun Dec 20"
    assert days(datetime(2026, 12, 20, 14, tzinfo=UTC)) == "Sun Dec 20"
    assert days(None) == "Sun Dec 20"  # a first run
    assert days(datetime(2026, 11, 2, tzinfo=UTC)) == "Mon Dec 14 to Sun Dec 20"


async def test_linkedin_s_date_is_the_day_they_accepted(collection_db):
    f = await fixture(collection_db)
    one, two, before = [await lead(f, n) for n in (1, 2, 3)]
    # `two` was accepted in the daily read, which gives no date; the connections list has it.
    late = await asked(f, two, ago(20), noticed=ago(1))
    was = await asked(f, before, ago(20), noticed=ago(1))
    waiting = await asked(f, one, ago(20))
    run = UUID(await a_run(f))
    async with f.db.pool.acquire() as conn:
        assert await requests.connected_now(
            conn, f.project.id, USER, one, run_id=run, connected_at=ago(9)
        )
        # A connection older than the request is no answer to it.
        dates = {two: ago(12), before: ago(300)}
        assert await requests.date_accepts(conn, f.project.id, USER, dates) == 1
        assert await requests.date_accepts(conn, f.project.id, USER, dates) == 0
        rows = await conn.fetch("SELECT id, status, accepted_at FROM linkedin_requests")
    found = {row["id"]: (row["status"], row["accepted_at"]) for row in rows}
    assert found == {
        waiting: ("accepted", ago(9)),
        late: ("accepted", ago(12)),
        was: ("accepted", None),
    }
    assert (await period(f, ago(13), ago(8)))["accepted"] == 2


async def test_the_migration_dates_what_was_accepted_before_it(collection_db):
    f = await fixture(collection_db)
    dated, undated = await lead(f, 1), await lead(f, 2)
    first, second = [await asked(f, p, ago(20), noticed=ago(1)) for p in (dated, undated)]
    async with f.db.pool.acquire() as conn:
        for person, days in ((dated, 11), (undated, 200)):
            await records.add_event(
                conn,
                f.project.id,
                person,
                kind="connected",
                event_key=f"linkedin:connected:{USER}",
                occurred_at=ago(days),
                detail={},
            )
        await records.add_event(
            conn,
            f.project.id,
            dated,
            kind="accepted",
            event_key=f"linkedin:accepted:{first}",
            occurred_at=ago(1),
            detail={"member": USER},
        )
        await conn.execute(MIGRATION)
        await conn.execute(MIGRATION)  # and again changes nothing
        rows = await conn.fetch("SELECT id, accepted_at FROM linkedin_requests")
        at = await conn.fetchval("SELECT occurred_at FROM record_events WHERE kind = 'accepted'")
    assert {row["id"]: row["accepted_at"] for row in rows} == {first: ago(11), second: None}
    assert at == ago(11)


async def test_the_daily_post_and_the_page_agree(collection_db):
    f = await fixture(collection_db)
    await made_up(f)
    acts = work(f, Cloud(f.db))
    run = await f.db.get_run(UUID(await a_run(f)))
    async with f.db.pool.acquire() as conn:
        report = await acts._report(conn, run, USER, {}, NOW)
    post = report["summary"] if isinstance(report["summary"], dict) else {}
    line = post["headline"]
    zone = UTC
    today = NOW.astimezone(zone).replace(hour=0, minute=0, second=0, microsecond=0)
    counts = await period(f, today - timedelta(days=1), today)
    # The inbox was never read here and a request still waits, so an empty day is not a 0.
    assert f"{counts['sent']} connection request" in line
    assert "not measured" in line
    rows = {row[0]: row[1:] for row in post["table"]["rows"]}
    assert rows["Founders"] == ["5", "3", "75% (3 of 4)", "1 of 3"]
    assert rows["Total"][0] == "8"
    assert "75% (3 of 4)" in report["document"]


async def test_a_teammate_s_note_never_reaches_the_post(collection_db):
    f = await fixture(collection_db)
    people = [await lead(f, n) for n in (1, 2)]
    for n, (person, kind, note) in enumerate(
        zip(people, ("member", "run"), ("Rude on the phone.", "Asked for a demo."), strict=True), 1
    ):
        await asked(f, person, ago(9), accepted=ago(8))
        await said(f, n, ("in", NOW - timedelta(minutes=5), "Tell me more."))
        await f.db.pool.execute(
            "UPDATE records SET lead_status = 'handed_over', status_note = $2, "
            "status_set_by_kind = $3 WHERE id = $1",
            person,
            note,
            kind,
        )
    acts = work(f, Cloud(f.db))
    run = await f.db.get_run(UUID(await a_run(f)))
    async with f.db.pool.acquire() as conn:
        report = await acts._report(conn, run, USER, {}, NOW)
    said_of_them = json.dumps(report["summary"]) + report["document"]
    assert "Asked for a demo." in said_of_them and "Rude" not in said_of_them


# ---- nobody counts for themselves ---------------------------------------------------------------

# Who may still count a row of these tables, and what for: none of it is shared with anyone.
OWN_COUNTS = {
    "outreach_numbers": "the one place",
    "linkedin_requests": "pacing: how many LinkedIn allows, how many wait",
    "linkedin_withdrawals": "pacing: how many old requests were tried today",
    "campaign_run": "pacing: the week's ceiling",
    "campaign_run_activities": "the run's own message limit",
    "linkedin_messages_store": "pacing and limits",
    "linkedin_messages_activities": "pacing and limits",
    "linkedin_campaign": "runs pinned to the retired tag campaign",
    "linkedin_inbox_store": "how much of the inbox was stored",
    "linkedin_inbox_activities": "how much of the inbox was stored",
    "procedure_control": "how many messages a stop held back",
    "ops_watch": "alerts for operators",
    "ops_checks": "whether a line of requests stood still, for operators",
    "campaigns": "each person's own messages and state, not a total",
    "people_service": "requests waiting or never sent, by tag",
}
TABLES = re.compile(r"\b(?:FROM|JOIN)\s+linkedin_(?:requests|messages|inbox_messages)\b")
COUNTS = re.compile(r"\bcount\(", re.I)
RATES = re.compile(r"\b(?:accepted|acceptance|replied|reply)_rate\b\s*[:=]")


def _strings(tree: ast.AST):
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            yield "".join(v.value if isinstance(v, ast.Constant) else " ? " for v in node.values)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value


async def test_no_other_module_counts_outreach_for_itself():
    """A new count of requests, messages or replies belongs in outreach_numbers.py: a second
    one is how the page, the posts and the weekly update came to disagree."""

    offenders = []
    for path in sorted(SRC.glob("**/*.py")):
        if path.stem in OWN_COUNTS:
            continue
        source = path.read_text(encoding="utf-8")
        if TABLES.search(source) and any(
            TABLES.search(text) and COUNTS.search(text) for text in _strings(ast.parse(source))
        ):
            offenders.append(f"{path.name} counts outreach rows")
        if RATES.search(source):
            offenders.append(f"{path.name} works out its own rate")
    assert offenders == []
    # What the weekly update says about outreach and leads comes from here too.
    pack = (SRC / "weekly_update_pack.py").read_text(encoding="utf-8")
    assert not TABLES.search(pack)
    for name in ("leads", "contacts", "messages", "period", "standing"):
        assert f"numbers.{name}(" in pack
    assert weekly_update_pack.PEOPLE_EVENTS
