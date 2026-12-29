"""A sender's campaigns run end to end: leads are placed by a model, connection requests are
queued with each lead's note, messages go out with each lead's words, and a reply hands the
lead over.

Real migrations and SQL in a disposable database; LinkedIn and the model are synthetic.
"""

from __future__ import annotations

import json
import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_leads import lead
from test_linkedin_campaign import InboxCloud, sending_on, thread
from test_linkedin_campaign import no_temporal as no_temporal
from test_linkedin_engagers import fixture
from test_linkedin_requests_flow import STARTED, Clock

from tin_lite import campaign_run as cr
from tin_lite import campaign_run_activities, campaigns, linkedin_messages_activities
from tin_lite import linkedin_requests as requests
from tin_lite import outreach_numbers as numbers
from tin_lite import people_records as records
from tin_lite.campaign_run_activities import CampaignsActivities

pytestmark = pytest.mark.asyncio

REQUEST = {"kind": "connection_request", "body": "Hi {first_name}, glad to connect."}
AFTER = {
    "kind": "message_after_accept",
    "delay_days": 0,
    "body": "Thanks {first_name}. How is {company} hiring? See acme.com/demo",
}
FOLLOW = {"kind": "follow_up", "delay_days": 10, "body": "Still open to a chat, {first_name}?"}


def monday() -> datetime:
    """The next Monday at 10:00 UTC: inside the sending window, after everything saved now."""

    now = datetime.now(UTC)
    day = now + timedelta(days=(7 - now.weekday()) % 7 or 7)
    return day.replace(hour=10, minute=0, second=0, microsecond=0)


@pytest.fixture
def clock(monkeypatch):
    clock = Clock(monday())
    monkeypatch.setattr(campaign_run_activities, "datetime", clock())
    monkeypatch.setattr(linkedin_messages_activities, "datetime", clock())
    return clock


class Router:
    """The model: answers each kind of question as told, and keeps what it was asked."""

    configured_providers = frozenset({cr.ROUTE.provider})

    def __init__(self, **answers):
        self.answers, self.asked = answers, []

    async def generate(self, route, request, *, timeout_seconds):
        assert route == cr.ROUTE.key
        asked = json.loads(request.messages[0].content)
        self.asked.append((request.output_schema_name, asked))
        answer = self.answers.get(request.output_schema_name)
        parsed = answer(asked) if callable(answer) else answer
        return SimpleNamespace(parsed=parsed, usage=None, text="", model="gemini-4-neon")

    def of(self, name):
        return [asked for kind, asked in self.asked if kind == name]


class Cloud(InboxCloud):
    """LinkedIn: the inbox, and each message a run sends."""

    def __init__(self, db, **kwargs):
        super().__init__(db, **kwargs)
        self.sent = []
        self.seconds = []
        # What the send's read of the thread finds, by profile, in turn: "moved", "unchecked".
        self.found: dict[str, list[str]] = {}

    async def engagement(self, conn, *, execution_key, run_id, session, packet, seconds=270):
        if packet["kind"] != "linkedin_message":
            return await super().engagement(
                conn,
                execution_key=execution_key,
                run_id=run_id,
                session=session,
                packet=packet,
                seconds=seconds,
            )
        self.sent.append(packet)
        self.seconds.append(seconds)
        await self.db.save_effect_progress(
            conn, execution_key=execution_key, result={"sandbox_id": f"sandbox-m{len(self.sent)}"}
        )
        found = self.found.get(packet["profile"])
        outcome = found.pop(0) if found else "sent"
        return {
            "profile": packet["profile"],
            "outcome": outcome,
            "member": packet["profile"],
            "first_name": "Person",
            "thread": f"urn:li:messagingThread:2-{len(self.sent)}" if outcome == "sent" else None,
            "message": None,
        }


def work(f, cloud, router=None):
    return CampaignsActivities(
        database=f.db,
        storage=f.storage,
        settings=f.store.settings,
        cipher=f.cipher,
        cloud=cloud,
        router=router,
    )


async def campaign(f, name, steps, *, status="active", personalize=True) -> UUID:
    async with f.db.pool.acquire() as conn:
        cid = await campaigns.create(conn, f.project.id, name=name, sender=USER, member=USER)
        await campaigns.save_steps(conn, f.project.id, cid, steps, member=USER)
        if not personalize:
            await campaigns.set_personalize(conn, f.project.id, cid, False)
        if status == "active":
            await campaigns.set_status(conn, f.project.id, cid, "active")
    return cid


async def join(f, cid, *people):
    async with f.db.pool.acquire() as conn:
        return await campaigns.enroll(
            conn, f.project.id, cid, list(people), by_kind="member", by=USER
        )


async def connected(f, record_id):
    async with f.db.pool.acquire() as conn:
        await records.set_relationship(
            conn, f.project.id, record_id, USER, "connected", set_by="test"
        )


async def a_run(f) -> str:
    workflow_id = await f.db.pool.fetchval("SELECT id FROM workflows WHERE key=$1", cr.KEY)
    if workflow_id is None:
        workflow_id = uuid4()
        await f.db.pool.execute(
            """INSERT INTO workflows (id,key,title,executor,definition_repo_id,
                    definition_path,current_commit_sha,version_label,definition)
               VALUES ($1,$2,$2,$2,'registry/workflows','c.json',$3,'1','{}')""",
            workflow_id,
            cr.KEY,
            "c" * 40,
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
        cr.KEY,
        "c" * 40,
        f"{cr.KEY}:{run_id}",
        str(run_id),
        USER,
        json.dumps({"project_id": str(f.project.id)}),
    )
    return str(run_id)


async def send_all(acts, run_id, clock, *, steps=40) -> None:
    """The workflow's send loop, moving the clock over each wait."""

    for _ in range(steps):
        step = await acts.campaigns_next(run_id)
        if step["action"] == "done":
            return
        if step["action"] == "wait":
            clock.now += timedelta(seconds=step["seconds"])
            continue
        sent = await acts.campaigns_send({"run_id": run_id, "message_id": step["message_id"]})
        if sent.get("outcome") == "wait":
            clock.now += timedelta(seconds=sent.get("wait") or 60)
    raise AssertionError("the run never finished")


async def accept(f, *people, days=2):
    """LinkedIn sent these people's requests and they accepted."""

    at = datetime.now(UTC) - timedelta(days=days)
    for record_id in people:
        await f.db.pool.execute(
            "UPDATE linkedin_requests SET status = 'accepted', sent_at = $2::timestamptz, "
            "settled_at = $2::timestamptz + interval '1 hour' WHERE record_id = $1",
            record_id,
            at,
        )


async def enrollment(f, record_id):
    return await f.db.pool.fetchrow(
        "SELECT * FROM campaign_enrollments WHERE record_id = $1 ORDER BY enrolled_at DESC LIMIT 1",
        record_id,
    )


def row(**more):
    """A lead in a campaign, as `campaigns._PEOPLE` reads one."""

    return {"enrolled_at": datetime(2026, 12, 1, tzinfo=UTC), **more}


# ---- what a lead is due ------------------------------------------------------------------------


def test_a_wait_counts_calendar_days_in_the_project_s_zone():
    steps = [REQUEST, {**AFTER, "delay_days": 1}, {**FOLLOW, "delay_days": 3}]
    zone = {"request_status": "accepted", "zone": "America/Chicago"}

    def action(lead, *at):
        now = datetime(*at, tzinfo=ZoneInfo("America/Chicago"))
        return campaigns.next_step(steps, lead, now)["action"]

    # Tuesday's 8:00 run saw the accept 33 seconds in: Wednesday's run sends, not Thursday's.
    seen = datetime(2026, 12, 22, 8, 0, 33, tzinfo=ZoneInfo("America/Chicago"))
    accepted = row(**zone, settled_at=seen)
    assert action(accepted, 2026, 12, 22, 20) == "wait"
    assert action(accepted, 2026, 12, 23, 8) == "message"
    # The same for a follow-up, whose message went two minutes into its run.
    had_one = {**accepted, "message_times": [datetime(2026, 12, 23, 14, 2, tzinfo=UTC)]}
    assert action(had_one, 2026, 12, 25, 8) == "wait"
    assert action(had_one, 2026, 12, 26, 8) == "message"
    # Tuesday evening in Chicago is Wednesday in UTC: the day is the project's.
    late = row(**zone, settled_at=datetime(2026, 12, 23, 3, tzinfo=UTC))
    assert action(late, 2026, 12, 23, 8) == "message"
    # A step with no wait goes at once.
    at_once = [REQUEST, {**AFTER, "delay_days": 0}]
    assert campaigns.next_step(at_once, accepted, seen)["action"] == "message"


async def test_a_lead_is_due_the_request_then_each_message_on_its_day():
    steps = [REQUEST, {**AFTER, "delay_days": 1}, FOLLOW]
    now = datetime(2026, 12, 10, 8, tzinfo=UTC)
    day = timedelta(days=1)
    assert campaigns.next_step(steps, row(), now) == {"action": "request", "note": REQUEST["body"]}
    assert campaigns.next_step(steps, row(request_status="sent"), now)["why"] == "request"
    assert campaigns.next_step(steps, row(request_status="refused"), now) == {
        "action": "none",
        "why": "undeliverable",
    }
    # The first refusal waits for its day, then the request goes again.
    refused = row(request_status="refused", ask_again_at=now + day)
    assert campaigns.next_step(steps, refused, now) == {
        "action": "wait",
        "why": "refused",
        "until": now + day,
    }
    assert campaigns.next_step(steps, refused, now + day)["action"] == "request"
    assert campaigns.next_step(steps, row(request_status="not_pending"), now)["why"] == (
        "not_accepted"
    )
    accepted = row(request_status="accepted", settled_at=now - day / 6)
    waiting = campaigns.next_step(steps, accepted, now)
    assert waiting["action"] == "wait" and waiting["until"] == datetime(2026, 12, 11, tzinfo=UTC)
    due = campaigns.next_step(steps, {**accepted, "settled_at": now - 2 * day}, now)
    assert (due["action"], due["step"], due["kind"]) == ("message", 1, "message_after_accept")
    # A connection skips the request.
    assert campaigns.next_step(steps, row(relationship="connected"), now)["step"] == 1
    had_one = {**accepted, "message_times": [now - 3 * day]}
    assert campaigns.next_step(steps, had_one, now)["why"] == "delay"
    assert (
        campaigns.next_step(steps, {**accepted, "message_times": [now - 11 * day]}, now)["kind"]
        == "follow_up"
    )
    assert campaigns.next_step(steps, {**had_one, "messages_waiting": 1}, now)["why"] == "sending"
    assert campaigns.next_step(steps, {**had_one, "messages_failed": 2}, now)["why"] == (
        "undeliverable"
    )
    done = {**accepted, "message_times": [now - 20 * day, now - 5 * day]}
    assert campaigns.next_step(steps, done, now) == {"action": "none", "why": "done"}
    assert campaigns.next_step(steps, {**had_one, "replied_at": now}, now)["why"] == "replied"
    # The sender wrote them by hand: the sequence stops, even before its first message.
    assert campaigns.next_step(steps, {**had_one, "by_hand_at": now}, now)["why"] == "by_hand"
    early = {**accepted, "settled_at": now - 2 * day, "by_hand_at": now - day}
    assert campaigns.next_step(steps, early, now) == {"action": "none", "why": "by_hand"}
    # A campaign with no request never writes to someone who isn't a connection.
    assert campaigns.next_step([AFTER], row(), now) == {"action": "none", "why": "not_connected"}


async def test_the_model_s_placement_is_checked_by_code():
    opens = {"id": uuid4(), "steps": [REQUEST, AFTER]}
    writes = {"id": uuid4(), "steps": [AFTER]}
    leads = [
        {"id": uuid4(), "askable": True, "connected": False},
        {"id": uuid4(), "askable": False, "connected": True},
        {"id": uuid4(), "askable": True, "connected": False},
        {"id": uuid4(), "askable": True, "connected": False},
    ]
    output = {
        "decisions": [
            {"lead": "L0", "campaign": "C0", "reason": "Runs hiring."},
            # Named twice: the first answer stands.
            {"lead": "L0", "campaign": None, "reason": "No."},
            {"lead": "L1", "campaign": "C1", "reason": "A connection who hires."},
            # Not a connection, in a campaign that only writes to connections.
            {"lead": "L2", "campaign": "C1", "reason": "Hires."},
            # A lead and a campaign nobody gave it.
            {"lead": "L9", "campaign": "C0", "reason": "?"},
            "nonsense",
        ]
    }
    found = cr.decisions(output, [opens, writes], leads)
    assert [(d["campaign_id"], d["reason"]) for d in found] == [
        (opens["id"], "Runs hiring."),
        (writes["id"], "A connection who hires."),
        (None, "Not a connection of the sender."),
    ]
    # The fourth lead wasn't answered for: no decision, so the next run asks again.
    assert leads[3]["id"] not in {d["record_id"] for d in found}
    assert cr.decisions("plausible but unusable", [opens], leads) == []
    assert (
        cr.decisions(
            {"decisions": [{"lead": "L0", "campaign": "C7", "reason": "x"}]}, [opens], leads
        )[0]["campaign_id"]
        is None
    )


async def test_an_adapted_message_goes_only_when_code_can_send_it():
    draft = "Thanks Ada. How is Acme hiring? See acme.com/demo or https://acme.com/talk."
    ok = "Thanks Ada. How is hiring going at Acme this quarter? See acme.com/demo or https://acme.com/talk."
    assert cr.personalized({"message": f"  {ok} "}, draft) == ok
    for bad in (
        None,
        "words",
        {"message": 3},
        {"message": ""},
        {"message": "Thanks {first_name}. " + draft},
        {"message": draft + " More at https://evil.example/x"},
        {"message": draft.replace("acme.com/demo", "acme.co/demo")},
        {"message": "Hi."},
        {"message": draft + " and more" * 60},
    ):
        assert cr.personalized(bad, draft) is None


def test_the_run_s_line_counts_people_not_leads():
    # Anyone open can join a campaign; a lead is a good fit who shows interest.
    said = cr.sentence({"campaigns": 1, "enrolled": 5, "queued": 1})
    assert said.startswith("5 people joined a campaign, 1 connection request lined up")
    assert cr.sentence({"campaigns": 1, "enrolled": 1}).startswith("1 person joined a campaign")


async def test_an_answer_code_can_t_use_hands_the_lead_over():
    assert cr.verdict(None)["status"] == "handed_over"
    assert cr.verdict({"status": "closed", "close_reason": "bored", "note": "No."}) == {
        "status": "handed_over",
        "close_reason": None,
        "note": "No.",
        "reply": "other",
    }
    assert cr.verdict({"status": "closed", "close_reason": "lost", "note": "Uses a rival."}) == {
        "status": "closed",
        "close_reason": "lost",
        "note": "Uses a rival.",
        "reply": "negative",
    }
    # Only a plain yes counts as interest; an answer from before it was asked for doesn't say.
    said = {"status": "handed_over", "note": "Wants a call."}
    assert cr.verdict({**said, "positive": True})["reply"] == "positive"
    for unclear in ({}, {"positive": False}, {"positive": "yes"}):
        assert cr.verdict({**said, **unclear})["reply"] == "other"


# ---- the run -----------------------------------------------------------------------------------


def place(asked):
    """Person 1 and Person 2 join the first campaign; nobody else joins anything."""

    return {
        "decisions": [
            {
                "lead": item["ref"],
                "campaign": "C0" if item["name"] in ("Person 1", "Person 2") else None,
                "reason": f"{item['name']} hires." if item["name"] != "Person 3" else "Not hiring.",
            }
            for item in asked["leads"]
        ]
    }


def adapt(asked):
    if asked["person"]["name"] == "Person 1":
        return {"message": asked["draft"].replace("How is", "How is the team at")}
    # A link the draft doesn't have: the saved words go instead.
    return {"message": asked["draft"] + " https://elsewhere.example"}


async def test_a_run_places_leads_asks_them_writes_them_and_hands_over_a_reply(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=4)
    one = await lead(f, 1, fit=87, company="Acme")
    two = await lead(f, 2, fit=74, company="Beta")
    three = await lead(f, 3, fit=45, company="Gamma")
    customer = await lead(f, 4, fit=87, customer="yes")
    cid = await campaign(f, "Founders", [REQUEST, AFTER, FOLLOW])
    router = Router(
        campaign_enrollment=place,
        campaign_message=adapt,
        campaign_reply={"status": "handed_over", "close_reason": None, "note": "Wants a call."},
    )
    cloud = Cloud(f.db)
    acts = work(f, cloud, router)

    first = await a_run(f)
    assert await acts.campaigns_enroll(first) == {
        "campaigns": 1,
        "enrolled": 2,
        "passed": 1,
        "moved": 0,
    }
    asked = router.of("campaign_enrollment")[0]
    # The customer is never offered, and the model reads no ID or link.
    assert [item["name"] for item in asked["leads"]] == ["Person 1", "Person 2", "Person 3"]
    assert str(one) not in json.dumps(asked) and "linkedin.com" not in json.dumps(asked)
    assert asked["campaigns"][0]["connections_only"] is False
    joined = await enrollment(f, one)
    assert joined["campaign_id"] == cid and joined["enrolled_by_kind"] == "run"
    assert joined["reason"] == "Person 1 hires."
    assert await enrollment(f, customer) is None
    passed = await f.db.pool.fetchrow("SELECT * FROM campaign_passes WHERE record_id = $1", three)
    assert passed["reason"] == "Not hiring." and passed["sender"] == USER
    # A retry asks nothing again, and a later run doesn't ask about the lead it left out.
    assert (await acts.campaigns_enroll(first))["enrolled"] == 0
    assert len(router.of("campaign_enrollment")) == 1

    assert await acts.campaigns_top_up(first) == {"queued": 2, "refused": None, "slow": None}
    asks = await f.db.pool.fetch(
        "SELECT q.record_id, q.note, q.status, b.campaign_id FROM linkedin_requests q "
        "JOIN linkedin_request_batches b ON b.id = q.batch_id ORDER BY q.queued_at, q.id"
    )
    assert [(r["record_id"], r["note"], r["status"]) for r in asks] == [
        (one, "Hi Person, glad to connect.", "queued"),
        (two, "Hi Person, glad to connect.", "queued"),
    ]
    assert {r["campaign_id"] for r in asks} == {cid}
    # The sender's own sending run was started for the batch.
    assert len(STARTED) == 1 and STARTED[0][2] == USER
    assert (await acts.campaigns_accepted(first)).get("accepted", 0) == 0
    # Nothing has gone out: no inbox is read and no message is written.
    assert (await acts.campaigns_conversations({"run_id": first, "read": 0}))["outcome"] == (
        "nothing"
    )
    assert await acts.campaigns_replies(first) == {
        "replies": 0,
        "handed_over": 0,
        "closed": 0,
        "by_hand": 0,
    }
    drafted = await acts.campaigns_draft({"run_id": first, "inbox_read": True})
    assert drafted["drafted"] == 0
    assert (await acts.campaigns_next(first))["action"] == "done"
    await acts.campaigns_publish(
        {"run_id": first, "notes": {"campaigns": 1, "enrolled": 2, "passed": 1, "queued": 2}}
    )

    # Both accept. The next run writes each their first message.
    await accept(f, one, two)
    second = await a_run(f)
    assert (await acts.campaigns_enroll(second))["enrolled"] == 0
    assert len(router.of("campaign_enrollment")) == 1
    assert (await acts.campaigns_top_up(second))["queued"] == 0
    # A first message waits too when the inbox wasn't read: the sender may have written them.
    held = await acts.campaigns_draft({"run_id": second, "inbox_read": False})
    assert (held["drafted"], held["held"]) == (0, 2)
    drafted = await acts.campaigns_draft({"run_id": second, "inbox_read": True})
    assert (drafted["drafted"], drafted["adapted"], drafted["held"]) == (2, 1, 0)
    written = router.of("campaign_message")
    assert [item["person"]["name"] for item in written] == ["Person 1", "Person 2"]
    # The model reads what Tin knows about the person, never an ID or a link.
    assert {"name", "title", "company"} <= set(written[0]["person"])
    assert "linkedin.com" not in json.dumps(written) and str(one) not in json.dumps(written)
    await send_all(acts, second, clock)
    assert [packet["message"] for packet in cloud.sent] == [
        "Thanks Person. How is the team at Acme hiring? See acme.com/demo",
        "Thanks Person. How is Beta hiring? See acme.com/demo",
    ]
    rows = await f.db.pool.fetch(
        "SELECT * FROM linkedin_messages WHERE run_id = $1 ORDER BY position", UUID(second)
    )
    assert [(r["status"], r["step"], r["step_kind"]) for r in rows] == [
        ("sent", 1, "message_after_accept")
    ] * 2
    assert rows[0]["enrollment_id"] == joined["id"] and rows[0]["campaign_id"] == cid
    assert (
        await f.db.pool.fetchval(
            "SELECT count(*) FROM record_events WHERE kind = 'messaged' AND record_id = ANY($1)",
            [one, two],
        )
        == 2
    )
    # A retry of the draft writes nobody twice.
    again = await acts.campaigns_draft({"run_id": second, "inbox_read": True})
    assert again["drafted"] == 0 and len(cloud.sent) == 2

    # Person 1 writes back. Eleven days on, the follow-up is due for Person 2 alone.
    clock.now += timedelta(days=11)
    replied_at = rows[0]["sent_at"] + timedelta(hours=1)
    cloud.conversations = [thread("2-one", 1, replied_at)]
    cloud.messages = {
        "2-one": [
            {
                "id": "m1",
                "created_at": replied_at.isoformat(),
                "direction": "inbound",
                "body": "Sure, can we talk Thursday?",
            }
        ]
    }
    third = await a_run(f)
    await acts.campaigns_enroll(third)
    await acts.campaigns_top_up(third)
    read = await acts.campaigns_conversations({"run_id": third, "read": 0})
    assert read["outcome"] == "read"
    assert (await acts.campaigns_messages({"run_id": third, "read": 0}))["outcome"] == "read"
    assert await acts.campaigns_replies(third) == {
        "replies": 1,
        "handed_over": 1,
        "closed": 0,
        "by_hand": 0,
    }
    judged = router.of("campaign_reply")[0]
    assert judged["thread"][-1] == {"from": "person", "text": "Sure, can we talk Thursday?"}
    left = await enrollment(f, one)
    assert left["end_reason"] == "handed_over" and left["ended_at"] is not None
    status = await f.db.pool.fetchrow(
        "SELECT lead_status, status_note, status_set_by FROM records WHERE id = $1", one
    )
    assert (status["lead_status"], status["status_note"]) == ("handed_over", "Wants a call.")
    assert status["status_set_by"] == third
    # A retry settles nobody twice and buys no second reading.
    assert (await acts.campaigns_replies(third))["replies"] == 0
    assert len(router.of("campaign_reply")) == 1

    # A follow-up waits when the inbox wasn't read: Tin can't know they didn't reply.
    held = await acts.campaigns_draft({"run_id": third, "inbox_read": False})
    assert (held["drafted"], held["held"]) == (0, 1)
    fourth = await a_run(f)
    drafted = await acts.campaigns_draft({"run_id": fourth, "inbox_read": True})
    assert drafted["drafted"] == 1
    await send_all(acts, fourth, clock)
    assert cloud.sent[-1]["message"] == "Still open to a chat, Person?" and len(cloud.sent) == 3
    await acts.campaigns_publish(
        {
            "run_id": fourth,
            "notes": {"campaigns": 1, "enrolled": 0, "passed": 0, "queued": 0, "replies": 1},
        }
    )
    tree = f.storage.repo.trees[f.storage.repo.head]
    report = tree[cr.report_path(USER)][1].decode()
    assert "Founders" in report
    done = await f.db.pool.fetchrow("SELECT status FROM workflow_runs WHERE id = $1", UUID(fourth))
    assert done["status"] == "succeeded"

    # The sequence is done for Person 2: nothing more is ever written.
    clock.now += timedelta(days=30)
    fifth = await a_run(f)
    assert (await acts.campaigns_draft({"run_id": fifth, "inbox_read": True}))["drafted"] == 0


async def test_a_lead_the_sender_writes_by_hand_gets_nothing_more_from_the_sequence(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=4)
    one = await lead(f, 1, fit=87, company="Acme")
    two = await lead(f, 2, fit=74, company="Beta")
    cid = await campaign(f, "Founders", [REQUEST, AFTER, FOLLOW], personalize=False)
    await join(f, cid, one, two)
    cloud = Cloud(f.db)
    acts = work(f, cloud)
    first = await a_run(f)
    assert (await acts.campaigns_top_up(first))["queued"] == 2
    await accept(f, one, two)
    second = await a_run(f)
    assert (await acts.campaigns_draft({"run_id": second, "inbox_read": True}))["drafted"] == 2
    await send_all(acts, second, clock)
    sent = {
        r["enrollment_id"]: r
        for r in await f.db.pool.fetch(
            "SELECT * FROM linkedin_messages WHERE run_id = $1", UUID(second)
        )
    }
    to_one = sent[(await enrollment(f, one))["id"]]
    to_two = sent[(await enrollment(f, two))["id"]]

    # Both threads hold the request's note and Tin's own message, as LinkedIn shows them
    # (spacing changed); Person 2's also holds a message the sender wrote them himself.
    clock.now += timedelta(days=11)
    wrote = to_two["sent_at"] + timedelta(days=1)
    cloud.conversations = [thread("2-one", 1, to_one["sent_at"]), thread("2-two", 2, wrote)]

    def tins(mid, row):
        return {
            "id": mid,
            "created_at": row["sent_at"].isoformat(),
            "direction": "outbound",
            "body": row["body"].replace(" ", "  ") + "\n",
        }

    note = {
        "id": "note",
        "created_at": (to_one["sent_at"] - timedelta(hours=1)).isoformat(),
        "direction": "outbound",
        "body": "Hi Person, glad to connect.",
    }
    cloud.messages = {
        "2-one": [note, tins("t1", to_one)],
        "2-two": [
            {**note, "id": "note2"},
            tins("t2", to_two),
            {
                "id": "own",
                "created_at": wrote.isoformat(),
                "direction": "outbound",
                "body": "Saw your post on hiring. Free for a call Thursday?",
            },
        ],
    }
    third = await a_run(f)
    assert (await acts.campaigns_conversations({"run_id": third, "read": 0}))["outcome"] == "read"
    assert (await acts.campaigns_messages({"run_id": third, "read": 0}))["outcome"] == "read"
    assert await acts.campaigns_replies(third) == {
        "replies": 0,
        "handed_over": 0,
        "closed": 0,
        "by_hand": 1,
    }
    left = await enrollment(f, two)
    assert left["end_reason"] == "handed_over" and left["ended_at"] is not None
    status = await f.db.pool.fetchrow(
        "SELECT lead_status, status_note, status_set_by FROM records WHERE id = $1", two
    )
    assert (status["lead_status"], status["status_note"]) == ("handed_over", cr.BY_HAND_NOTE)
    assert status["status_set_by"] == third
    # Tin's own message and the note don't count as the sender's: Person 1 stays.
    assert (await enrollment(f, one))["ended_at"] is None
    # A retry settles nobody twice.
    assert (await acts.campaigns_replies(third))["by_hand"] == 0

    # Only Person 1 is followed up.
    drafted = await acts.campaigns_draft({"run_id": third, "inbox_read": True})
    assert drafted["drafted"] == 1
    await send_all(acts, third, clock)
    assert len(cloud.sent) == 3
    assert cloud.sent[-1]["message"] == "Still open to a chat, Person?"
    # Its send reads the thread for news since the run began, and Tin's earlier words to
    # Person 1 aren't news.
    assert cloud.sent[-1]["guard"]["known"] == [to_one["body"]]
    last = await f.db.pool.fetchrow(
        "SELECT enrollment_id FROM linkedin_messages WHERE run_id = $1", UUID(third)
    )
    assert last["enrollment_id"] == (await enrollment(f, one))["id"]


async def test_a_message_goes_only_while_the_thread_is_as_the_run_s_read_left_it(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=4)
    one = await lead(f, 1, fit=87, company="Acme")
    two = await lead(f, 2, fit=74, company="Beta")
    cid = await campaign(f, "Founders", [REQUEST, AFTER, FOLLOW], personalize=False)
    await join(f, cid, one, two)
    cloud = Cloud(f.db)
    acts = work(f, cloud)
    first = await a_run(f)
    assert (await acts.campaigns_top_up(first))["queued"] == 2
    await accept(f, one, two)
    second = await a_run(f)
    assert (await acts.campaigns_draft({"run_id": second, "inbox_read": True}))["drafted"] == 2
    rows = {
        r["enrollment_id"]: r
        for r in await f.db.pool.fetch(
            "SELECT * FROM linkedin_messages WHERE run_id = $1", UUID(second)
        )
    }
    to_one = rows[(await enrollment(f, one))["id"]]
    to_two = rows[(await enrollment(f, two))["id"]]
    # Someone wrote in Person 1's thread after the run's inbox read; Person 2's thread can't be
    # read three times running, then can.
    cloud.found = {to_one["profile"]: ["moved"], to_two["profile"]: ["unchecked"] * 3}

    waits = []
    for _ in range(60):
        step = await acts.campaigns_next(second)
        if step["action"] == "done":
            break
        if step["action"] == "wait":
            clock.now += timedelta(seconds=step["seconds"])
            continue
        sent = await acts.campaigns_send({"run_id": second, "message_id": step["message_id"]})
        if sent.get("outcome") == "wait":
            waits.append(sent["wait"])
            clock.now += timedelta(seconds=sent["wait"])
    else:
        raise AssertionError("the run never finished")

    status = dict(
        await f.db.pool.fetch(
            "SELECT id, status FROM linkedin_messages WHERE run_id = $1", UUID(second)
        )
    )
    # Person 1 gets nothing; the next run's read says whether it was a reply or the sender's.
    assert status[to_one["id"]] == "not_sent"
    assert (await enrollment(f, one))["ended_at"] is None
    # Person 2's message waited each time nothing could be read, and after the third it is
    # left to the next day's run, which writes it again: it never went without a read.
    assert waits == [
        linkedin_messages_activities.UNCHECKED_WAIT,
        linkedin_messages_activities.UNCHECKED_WAIT,
        6 * 3600,
    ]
    assert status[to_two["id"]] == "lapsed"
    began = await f.db.pool.fetchval(
        "SELECT created_at FROM workflow_runs WHERE id = $1", UUID(second)
    )
    assert {packet["guard"]["since_ms"] for packet in cloud.sent} == {int(began.timestamp() * 1000)}
    assert set(cloud.seconds) == {linkedin_messages_activities.GUARDED_SECONDS}
    assert len(cloud.sent) == 4


async def test_a_campaign_without_a_request_writes_only_to_connections(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f)
    friend = await lead(f, 1, fit=87, company="Acme")
    stranger = await lead(f, 2, fit=87, company="Beta")
    await connected(f, friend)
    cid = await campaign(f, "Warm", [{**AFTER, "kind": "follow_up"}], personalize=False)
    # A member can't put a stranger in it either.
    said = await join(f, cid, stranger)
    assert said[str(stranger)] != "enrolled"
    router = Router(
        campaign_enrollment=lambda asked: {
            "decisions": [
                {"lead": item["ref"], "campaign": "C0", "reason": "Fits."}
                for item in asked["leads"]
            ]
        }
    )
    cloud = Cloud(f.db)
    acts = work(f, cloud, router)
    run_id = await a_run(f)
    counts = await acts.campaigns_enroll(run_id)
    assert (counts["enrolled"], counts["passed"]) == (1, 1)
    assert router.of("campaign_enrollment")[0]["campaigns"][0]["connections_only"] is True
    assert (await acts.campaigns_top_up(run_id))["queued"] == 0 and STARTED == []
    drafted = await acts.campaigns_draft({"run_id": run_id, "inbox_read": True})
    # The campaign's switch is off: the saved words go, and no model is asked.
    assert drafted["drafted"] == 1 and router.of("campaign_message") == []
    await send_all(acts, run_id, clock)
    assert [packet["message"] for packet in cloud.sent] == [
        "Thanks Person. How is Acme hiring? See acme.com/demo"
    ]


async def test_nothing_goes_to_a_lead_who_left_or_a_campaign_that_paused(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f)
    people = [await lead(f, i, fit=87, company="Acme") for i in (1, 2, 3)]
    for record_id in people:
        await connected(f, record_id)
    cid = await campaign(f, "Warm", [{**AFTER, "kind": "follow_up"}], personalize=False)
    assert set((await join(f, cid, *people)).values()) == {"enrolled"}
    cloud = Cloud(f.db)
    acts = work(f, cloud)
    run_id = await a_run(f)
    assert (await acts.campaigns_draft({"run_id": run_id, "inbox_read": True}))["drafted"] == 3
    # One lead is closed by a member while their message waits.
    async with f.db.pool.acquire() as conn:
        await records.set_lead_status(
            conn,
            f.project.id,
            people[0],
            "closed",
            set_by_kind="member",
            set_by=USER,
            close_reason="lost",
        )
    # Another's enrollment ends behind the queue's back: the send itself checks.
    await f.db.pool.execute(
        "UPDATE campaign_enrollments SET ended_at = now(), end_reason = 'removed_by_member' "
        "WHERE record_id = $1",
        people[1],
    )
    step = await acts.campaigns_next(run_id)
    while step["action"] == "wait":
        clock.now += timedelta(seconds=step["seconds"])
        step = await acts.campaigns_next(run_id)
    statuses = {}
    for _ in range(6):
        if step["action"] == "done":
            break
        if step["action"] == "wait":
            clock.now += timedelta(seconds=step["seconds"])
        else:
            await acts.campaigns_send({"run_id": run_id, "message_id": step["message_id"]})
        step = await acts.campaigns_next(run_id)
    for r in await f.db.pool.fetch(
        "SELECT e.record_id, m.status FROM linkedin_messages m "
        "JOIN campaign_enrollments e ON e.id = m.enrollment_id"
    ):
        statuses[r["record_id"]] = r["status"]
    assert statuses == {people[0]: "not_sent", people[1]: "not_sent", people[2]: "sent"}
    assert len(cloud.sent) == 1

    # Pausing the campaign pulls what still waits.
    more = [await lead(f, i, fit=74, company="Acme") for i in (4, 5)]
    for record_id in more:
        await connected(f, record_id)
    await join(f, cid, *more)
    later = await a_run(f)
    assert (await acts.campaigns_draft({"run_id": later, "inbox_read": True}))["drafted"] == 2
    async with f.db.pool.acquire() as conn:
        await campaigns.set_status(conn, f.project.id, cid, "paused")
    assert (await acts.campaigns_next(later))["action"] == "done"
    assert len(cloud.sent) == 1
    # A paused campaign is not sent for at all.
    paused = await a_run(f)
    assert (await acts.campaigns_draft({"run_id": paused, "inbox_read": True}))["drafted"] == 0


async def test_a_lead_linkedin_won_t_take_leaves_and_isn_t_placed_again(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f)
    one = await lead(f, 1, fit=87, company="Acme")
    cid = await campaign(f, "Founders", [REQUEST, AFTER])
    await join(f, cid, one)
    router = Router(campaign_enrollment=place)
    acts = work(f, Cloud(f.db), router)
    run_id = await a_run(f)
    assert (await acts.campaigns_top_up(run_id))["queued"] == 1
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'refused', settled_at = now() WHERE record_id = $1",
        one,
    )
    later = await a_run(f)
    assert (await acts.campaigns_top_up(later))["queued"] == 0
    assert (await enrollment(f, one))["end_reason"] == "undeliverable"
    # They aren't offered to the model again.
    assert (await acts.campaigns_enroll(later))["enrolled"] == 0
    assert router.of("campaign_enrollment") == []


async def test_a_lead_linkedin_refused_stays_and_is_asked_again(collection_db, no_temporal, clock):
    f = await fixture(collection_db)
    await sending_on(f)
    one = await lead(f, 1, fit=87, company="Acme")
    cid = await campaign(f, "Founders", [REQUEST, AFTER])
    await join(f, cid, one)
    acts = work(f, Cloud(f.db), Router())
    assert (await acts.campaigns_top_up(await a_run(f)))["queued"] == 1
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'refused', settled_at = now(), "
        "ask_again_at = now() + interval '22 days' WHERE record_id = $1",
        one,
    )
    assert (await acts.campaigns_top_up(await a_run(f)))["queued"] == 0
    assert (await enrollment(f, one))["end_reason"] is None
    # Their day has come, by the run's clock and by Postgres's.
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET ask_again_at = $1", min(clock.now, datetime.now(UTC))
    )
    assert (await acts.campaigns_top_up(await a_run(f)))["queued"] == 1
    # Refused again, with no other day: they leave.
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'refused', settled_at = now() "
        "WHERE status = 'queued'"
    )
    assert (await acts.campaigns_top_up(await a_run(f)))["queued"] == 0
    assert (await enrollment(f, one))["end_reason"] == "undeliverable"


async def test_leads_refused_before_the_change_return_to_their_campaign(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f)
    one, two = await lead(f, 1, fit=87), await lead(f, 2, fit=87)
    cid = await campaign(f, "Founders", [REQUEST, AFTER])
    await join(f, cid, one, two)
    acts = work(f, Cloud(f.db), Router())
    assert (await acts.campaigns_top_up(await a_run(f)))["queued"] == 2
    for person, status in ((one, "refused"), (two, "unknown_person")):
        await f.db.pool.execute(
            "UPDATE linkedin_requests SET status = $2, settled_at = now() WHERE record_id = $1",
            person,
            status,
        )
    await acts.campaigns_top_up(await a_run(f))
    assert (await enrollment(f, one))["end_reason"] == "undeliverable"
    path = Path(__file__).parents[1] / "migrations/139_linkedin_refused_requests.sql"
    await f.db.pool.execute(path.read_text())
    assert (await enrollment(f, one))["ended_at"] is None
    assert (await enrollment(f, two))["end_reason"] == "undeliverable"
    waits = await f.db.pool.fetchval(
        "SELECT ask_again_at - settled_at FROM linkedin_requests WHERE record_id = $1", one
    )
    assert waits == timedelta(days=requests.REASK_DAYS)


async def test_someone_refused_outside_a_campaign_is_asked_again_by_the_daily_run(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f)
    one = await lead(f, 1, fit=87)
    async with f.db.pool.acquire() as conn:
        await requests.ask(conn, f.project.id, USER, [one], request_id=uuid4())
        await conn.execute(
            "UPDATE linkedin_requests SET status = 'refused', settled_at = now(), "
            "ask_again_at = now() - interval '1 minute'"
        )
    acts = work(f, Cloud(f.db), Router())
    assert (await acts.campaigns_top_up(await a_run(f)))["queued"] == 1
    assert (await acts.campaigns_top_up(await a_run(f)))["queued"] == 0


async def test_requests_go_at_half_pace_after_linkedin_s_limit(collection_db, no_temporal, clock):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=8)
    people = [await lead(f, i, fit=87, company="Acme") for i in range(1, 9)]
    cid = await campaign(f, "Founders", [REQUEST, AFTER])
    await join(f, cid, *people)
    async with f.db.pool.acquire() as conn:
        cap = (await requests.sending(conn, f.project.id, USER))["weekly_cap"]
        full = await requests.room(conn, f.project.id, USER, clock.now)
        await requests.sending_event(conn, USER, "limit_hit", project_id=f.project.id)
    acts = work(f, Cloud(f.db))
    answer = await acts.campaigns_top_up(await a_run(f))
    # A day queues its seventh of the week's target, which is half the cap now. (The halved
    # first week used to keep the day's room under it, which hid a fifth written here.)
    half = math.ceil(cap / 2)
    assert answer["queued"] == min(full, math.ceil(half / cr.SEND_DAYS), len(people))
    assert "weekly limit" in answer["slow"]
    changed = await f.db.pool.fetch(
        "SELECT detail FROM linkedin_sending_events WHERE member = $1 AND kind = 'target_changed'",
        USER,
    )
    assert len(changed) == 1 and json.loads(changed[0]["detail"])["share"] == 0.5
    # The same pace the next day is not a change.
    await acts.campaigns_top_up(await a_run(f))
    assert (
        await f.db.pool.fetchval(
            "SELECT count(*) FROM linkedin_sending_events WHERE kind = 'target_changed'"
        )
        == 1
    )


async def test_half_pace_after_linkedin_s_limit_starts_when_sending_can_go_again():
    hit = datetime(2026, 12, 10, 15, tzinfo=UTC)
    limit = {"kind": "limit_hit", "at": hit}

    def slowed(days, *events):
        return cr.slowed_by_limit([limit, *events], hit + timedelta(days=days))

    # Held for seven days, then half pace for seven.
    assert [slowed(days) for days in (0, 6, 8, 13.9, 14)] == [True, True, True, True, False]
    # Resumed by the member on day 2: half pace for a week from then.
    early = {"kind": "resumed", "at": hit + timedelta(days=2)}
    assert [slowed(days, early) for days in (3, 8.9, 9)] == [True, True, False]
    # A resume from before the limit says nothing about it.
    before = {"kind": "resumed", "at": hit - timedelta(days=2)}
    assert slowed(10, before) is True
    # The limit met again after the hold starts both over.
    assert slowed(20, {"kind": "limit_hit", "at": hit + timedelta(days=7)}) is True
    assert not cr.slowed_by_limit([{"kind": "warning", "at": hit}], hit)


async def test_a_run_with_no_model_places_nobody_and_still_sends_saved_words(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f)
    one, two = await lead(f, 1, fit=87, company="Acme"), await lead(f, 2, fit=87)
    await connected(f, one)
    await connected(f, two)
    cid = await campaign(f, "Warm", [{**AFTER, "kind": "follow_up"}])
    await join(f, cid, one, two)
    await lead(f, 3, fit=87, company="Beta")
    cloud = Cloud(f.db)
    acts = work(f, cloud)
    run_id = await a_run(f)
    assert await acts.campaigns_enroll(run_id) == {
        "campaigns": 1,
        "enrolled": 0,
        "passed": 0,
        "moved": 0,
    }
    drafted = await acts.campaigns_draft({"run_id": run_id, "inbox_read": True})
    # Person 2 has no company for the words: they're skipped, with the reason kept.
    assert (drafted["drafted"], drafted["skipped"], drafted["adapted"]) == (1, 1, 0)
    assert await acts._kept(await acts._active(run_id), "skipped:messages") == [
        {"record_id": str(two), "reason": "Tin has no company"}
    ]


async def test_the_workflow_keeps_only_counts_and_ids_in_history():
    from temporalio import activity
    from temporalio.testing import WorkflowEnvironment
    from temporalio.worker import Replayer, Worker

    from tin_lite.workflows import LinkedInCampaignWorkflow

    calls = []
    message_id, project_id = str(uuid4()), str(uuid4())

    @activity.defn(name="linkedin_campaign_prepare")
    async def prepare(run_id):
        calls.append("prepare")
        return {"rows": True, "project_id": project_id}

    @activity.defn(name="people_engagement_refresh")
    async def refresh(control):
        calls.append(("engagement", control))
        # PostHog is away: the day's sending goes on.
        raise RuntimeError("PostHog didn't answer")

    @activity.defn(name="campaigns_enroll")
    async def enroll(run_id):
        calls.append("enroll")
        return {"campaigns": 2, "enrolled": 3, "passed": 1, "moved": 0}

    @activity.defn(name="campaigns_top_up")
    async def top_up(run_id):
        calls.append("top_up")
        return {"queued": 3, "refused": None, "slow": None}

    @activity.defn(name="campaigns_accepted")
    async def accepted(run_id):
        calls.append("accepted")
        return {"outcome": "read", "accepted": 2}

    @activity.defn(name="linkedin_requests_withdraw")
    async def withdraw(control):
        calls.append(("withdraw", control["read"]))
        return {"withdrawn": 12 if control["read"] == 0 else 3, "more": control["read"] == 0}

    @activity.defn(name="campaigns_conversations")
    async def conversations(control):
        calls.append(("conversations", control["read"]))
        return {"outcome": "read", "reason": None, "more": False}

    @activity.defn(name="campaigns_messages")
    async def messages(control):
        calls.append(("messages", control["read"]))
        return {"outcome": "read", "reason": None, "more": False}

    @activity.defn(name="campaigns_replies")
    async def replies(run_id):
        calls.append("replies")
        return {"replies": 1, "handed_over": 1, "closed": 0}

    @activity.defn(name="campaigns_draft")
    async def draft(control):
        calls.append(("draft", control["inbox_read"]))
        return {"drafted": 1, "held": 0, "skipped": 0, "adapted": 1}

    steps = iter(
        [
            {"action": "wait", "seconds": 600},
            {"action": "send", "message_id": message_id},
            {"action": "done"},
        ]
    )

    @activity.defn(name="campaigns_next")
    async def following(run_id):
        step = next(steps)
        calls.append(("next", step["action"]))
        return step

    @activity.defn(name="campaigns_send")
    async def send(control):
        calls.append(("send", control["message_id"]))
        return {"outcome": "sent", "status": "sent"}

    @activity.defn(name="campaigns_publish")
    async def publish(control):
        calls.append(("publish", control["notes"]))

    @activity.defn(name="linkedin_campaign_failure")
    async def failure(argument):
        raise AssertionError("The run must not fail")

    run_id = str(uuid4())
    async with await WorkflowEnvironment.start_time_skipping() as env:
        queue = f"campaigns-{uuid4()}"
        async with Worker(
            env.client,
            task_queue=queue,
            workflows=[LinkedInCampaignWorkflow],
            activities=[
                prepare,
                refresh,
                enroll,
                top_up,
                accepted,
                withdraw,
                conversations,
                messages,
                replies,
                draft,
                following,
                send,
                publish,
                failure,
            ],
        ):
            handle = await env.client.start_workflow(
                LinkedInCampaignWorkflow.run, run_id, id=f"{cr.KEY}:{run_id}", task_queue=queue
            )
            await handle.result()
            history = await handle.fetch_history()
    await Replayer(workflows=[LinkedInCampaignWorkflow]).replay_workflow(history)
    assert calls == [
        "prepare",
        ("engagement", {"project_id": project_id}),
        "enroll",
        "top_up",
        "accepted",
        # A full read asks for one more.
        ("withdraw", 0),
        ("withdraw", 1),
        ("conversations", 0),
        ("messages", 0),
        "replies",
        ("draft", True),
        ("next", "wait"),
        ("next", "send"),
        ("send", message_id),
        ("next", "done"),
        (
            "publish",
            {
                "campaigns": 2,
                "enrolled": 3,
                "passed": 1,
                "moved": 0,
                "queued": 3,
                "refused": None,
                "slow": None,
                "accepted": 2,
                "replies": 1,
                "held": 0,
                "skipped": 0,
            },
        ),
    ]


# ---- one workflow: tag campaigns, the week's target, moves, finished -----------------------------


async def test_a_run_saved_for_a_people_tag_runs_as_a_campaign_row(
    collection_db, no_temporal, clock
):
    from test_linkedin_campaign import NOTE, TAG, campaign_run, tagged

    from tin_lite import linkedin_campaign
    from tin_lite.linkedin_campaign_activities import LinkedInCampaignActivities

    f = await fixture(collection_db)
    await sending_on(f, daily_cap=4)
    best, good = await tagged(f, 1, fit=87), await tagged(f, 2, fit=74)
    await lead(f, 3, fit=87, company="Untagged")
    run_id = await campaign_run(f, by=USER, tag=TAG, note=NOTE)
    start = LinkedInCampaignActivities(
        database=f.db,
        storage=f.storage,
        settings=f.store.settings,
        cipher=f.cipher,
        cloud=Cloud(f.db),
        router=None,
    )
    # The run starts the walk over the account's rows, and its tag is a row of them.
    assert await start.campaign_prepare(run_id) == {"rows": True, "project_id": str(f.project.id)}
    cid = linkedin_campaign.campaign_of(SimpleNamespace(project_id=f.project.id), USER, TAG)
    async with f.db.pool.acquire() as conn:
        found = await cr.active(conn, f.project.id, USER)
    assert [(c["id"], c["tag"]) for c in found] == [(cid, TAG)]
    assert [(s["kind"], s["body"]) for s in found[0]["steps"]] == [("connection_request", NOTE)]

    acts = work(f, Cloud(f.db))
    # Code takes the tag's people, best fit first; nobody outside the tag joins without a model.
    assert await acts.campaigns_enroll(run_id) == {
        "campaigns": 1,
        "enrolled": 2,
        "passed": 0,
        "moved": 0,
    }
    assert (await acts.campaigns_top_up(run_id))["queued"] == 2
    rows = await f.db.pool.fetch(
        "SELECT q.record_id, q.note, b.campaign_id FROM linkedin_requests q "
        "JOIN linkedin_request_batches b ON b.id = q.batch_id ORDER BY q.queued_at, q.id"
    )
    assert {r["record_id"] for r in rows} == {best, good}
    assert {(r["note"], r["campaign_id"]) for r in rows} == {(NOTE, cid)}
    # It is a campaign like the others: it can be paused, and then nothing of it waits.
    async with f.db.pool.acquire() as conn:
        await campaigns.set_status(conn, f.project.id, cid, "paused")
        assert await cr.active(conn, f.project.id, USER) == []
        assert await campaigns.run_of(conn, f.project.id, USER) is None


async def test_the_model_sets_the_week_s_target_inside_the_ceiling(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f, daily_cap=10)
    cid = await campaign(f, "Founders", [REQUEST])
    await join(f, cid, *[await lead(f, i, fit=87, company="Acme") for i in range(1, 11)])
    async with f.db.pool.acquire() as conn:
        cap = (await requests.sending(conn, f.project.id, USER))["weekly_cap"]
        full = await requests.room(conn, f.project.id, USER, clock.now)
    router = Router(
        campaign_week_target={"weekly_target": cap // 4, "reason": "Many requests unanswered."}
    )
    acts = work(f, Cloud(f.db), router)
    answer = await acts.campaigns_top_up(await a_run(f))
    asked = router.of("campaign_week_target")[0]
    assert asked["ceiling"] == cap and asked["last_target"] is None
    assert answer["queued"] == min(full, math.ceil((cap // 4) / 7), 10)
    assert answer["slow"].startswith("Many")
    kept = json.loads(
        await f.db.pool.fetchval(
            "SELECT detail FROM linkedin_sending_events WHERE kind = 'target_changed'"
        )
    )
    assert (kept["target"], kept["by"]) == (cap // 4, "model")
    # The target stands for the week: the next day asks nobody.
    await acts.campaigns_top_up(await a_run(f))
    assert len(router.of("campaign_week_target")) == 1

    # After LinkedIn's limit the target is decided again, and code holds half the cap whatever
    # the model answers.
    async with f.db.pool.acquire() as conn:
        clock.now += timedelta(hours=1)
        await requests.sending_event(conn, USER, "limit_hit", project_id=f.project.id)
        found = await cr.signals(conn, f.project.id, USER, datetime.now(UTC))
    assert cr.target_due(found, datetime.now(UTC)) and cr.ceiling(found) == -(-cap // 2)
    assert cr.target_of({"weekly_target": cap, "reason": "All clear."}, found)[0] == -(-cap // 2)
    assert cr.target_of({"weekly_target": "many"}, found) is None
    assert cr.code_target(found)[0] == -(-cap // 2)


async def test_a_lead_the_run_placed_moves_when_another_campaign_fits_better(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    one, two = await lead(f, 1, fit=87, company="Acme"), await lead(f, 2, fit=87, company="Beta")
    first = await campaign(f, "Founders", [REQUEST])
    acts = work(f, Cloud(f.db), Router(campaign_enrollment=place))
    assert (await acts.campaigns_enroll(await a_run(f)))["enrolled"] == 2
    # A member places Person 2 themselves; a second campaign is made after.
    await join(f, first, two)
    async with f.db.pool.acquire() as conn:
        await campaigns.leave(conn, f.project.id, [two], "removed_by_member")
    await join(f, first, two)
    clock.now += timedelta(days=1)
    await f.db.pool.execute(
        "UPDATE campaign_enrollments SET enrolled_at = now() - interval '1 day'"
    )
    second = await campaign(f, "Visitors", [REQUEST])

    def better(asked):
        assert [c["name"] for c in asked["campaigns"]] == ["Founders", "Visitors"]
        # Only the lead the run placed is read again, with where they are now.
        assert [(item["name"], item["now_in"]) for item in asked["leads"]] == [("Person 1", "C0")]
        return {"decisions": [{"lead": "L0", "campaign": "C1", "reason": "Came from the site."}]}

    acts = work(f, Cloud(f.db), Router(campaign_enrollment=better))
    assert await acts.campaigns_enroll(await a_run(f)) == {
        "campaigns": 2,
        "enrolled": 0,
        "passed": 0,
        "moved": 1,
    }
    moved = await enrollment(f, one)
    assert moved["campaign_id"] == second and moved["reason"] == "Came from the site."
    assert (await enrollment(f, two))["campaign_id"] == first
    ended = await f.db.pool.fetchval(
        "SELECT end_reason FROM campaign_enrollments WHERE record_id = $1 AND campaign_id = $2",
        one,
        first,
    )
    assert ended == "moved"


async def test_a_campaign_with_nobody_left_and_nothing_new_is_finished(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f)
    one = await lead(f, 1, fit=87, company="Acme")
    await connected(f, one)
    done = await campaign(f, "Old", [{**AFTER, "kind": "follow_up"}])
    live = await campaign(f, "New", [REQUEST])
    await join(f, done, one)
    async with f.db.pool.acquire() as conn:
        await campaigns.leave(conn, f.project.id, [one], "removed_by_member")
    await f.db.pool.execute(
        "UPDATE campaign_enrollments SET enrolled_at = now() - interval '40 days', "
        "ended_at = now() - interval '30 days'"
    )
    await f.db.pool.execute("UPDATE campaigns SET updated_at = now() - interval '30 days'")
    acts = work(f, Cloud(f.db))
    await acts.campaigns_top_up(await a_run(f))
    status = dict(await f.db.pool.fetch("SELECT id, status FROM campaigns"))
    # The one that never had anyone keeps waiting for its first lead.
    assert status == {done: "finished", live: "active"}
    # Resume starts it again, and it isn't finished again the next day.
    async with f.db.pool.acquire() as conn:
        await campaigns.set_status(conn, f.project.id, done, "active")
    await acts.campaigns_top_up(await a_run(f))
    assert await f.db.pool.fetchval("SELECT status FROM campaigns WHERE id = $1", done) == "active"


async def test_a_request_nobody_accepted_still_counts_against_the_accepted_share(
    collection_db, no_temporal, clock
):
    f = await fixture(collection_db)
    await sending_on(f)
    one, two = await lead(f, 1, fit=87, company="Acme"), await lead(f, 2, fit=87, company="Beta")
    cid = await campaign(f, "Founders", [REQUEST])
    await join(f, cid, one, two)
    acts = work(f, Cloud(f.db))
    assert (await acts.campaigns_top_up(await a_run(f)))["queued"] == 2
    await accept(f, one)
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'not_pending', "
        "sent_at = now() - interval '25 days', settled_at = now() WHERE record_id = $1",
        two,
    )
    # The next run lets the lead who never accepted go; the campaign still counts asking them.
    await acts.campaigns_top_up(await a_run(f))
    assert (await enrollment(f, two))["end_reason"] == "undeliverable"
    async with f.db.pool.acquire() as conn:
        found = (await numbers.of_campaigns(conn, f.project.id, [cid], datetime.now(UTC)))[cid]
    # Person 1 was asked two days ago: too new for the rate, which is over Person 2 alone.
    assert (found["sent"], found["accepted"]) == (2, 1)
    assert found["acceptance"] == {"rate": 0.0, "count": 0, "of": 1}


async def test_one_saved_campaign_s_run_makes_the_sender_s_other_saved_campaigns_rows(
    collection_db, no_temporal, clock
):
    """Cruvo on 2.0.0: two saved tag campaigns on one member's LinkedIn. The first run of
    either makes both rows, so the other saved run can be archived and nothing is lost."""

    from test_linkedin_campaign import NOTE, TAG, campaign_run

    from tin_lite.linkedin_campaign_activities import LinkedInCampaignActivities

    f = await fixture(collection_db)
    await sending_on(f, daily_cap=4)
    run_id = await campaign_run(f, by=USER, tag=TAG, note=NOTE)
    workflow_id = await f.db.pool.fetchval(
        "SELECT workflow_id FROM workflow_runs WHERE id = $1", UUID(run_id)
    )

    async def saved(tag, *, account=USER, status="active"):
        configured = uuid4()
        await f.db.pool.execute(
            """INSERT INTO project_workflows
               (id, project_id, workflow_id, definition_commit_sha, name, inputs, input_schema,
                schedule, status, request_id, created_by_clerk_user_id)
               VALUES ($1,$2,$3,$4,$5,$6::jsonb,'{}'::jsonb,NULL,$7,$8,$9)""",
            configured,
            f.project.id,
            workflow_id,
            "d" * 40,
            f"LinkedIn campaign: {tag}",
            json.dumps({"project_id": str(f.project.id), "tag": tag, "account": account}),
            status,
            uuid4(),
            USER,
        )
        return configured

    warm = await saved("warm: 2nd degree")
    other_sender = await saved("someone else's", account="user_someoneelse")
    archived = await saved("archived one", status="archived")
    start = LinkedInCampaignActivities(
        database=f.db,
        storage=f.storage,
        settings=f.store.settings,
        cipher=f.cipher,
        cloud=Cloud(f.db),
        router=None,
    )
    await start.campaign_prepare(run_id)
    async with f.db.pool.acquire() as conn:
        found = await cr.active(conn, f.project.id, USER)
    tags = {c["tag"]: c for c in found}
    assert set(tags) == {TAG, "warm: 2nd degree"}
    assert tags["warm: 2nd degree"]["id"] == warm
    # A saved campaign with no note asks without one, as it did.
    assert [(s["kind"], s["body"]) for s in tags["warm: 2nd degree"]["steps"]] == [
        ("connection_request", "")
    ]
    ids = {r["id"] for r in await f.db.pool.fetch("SELECT id FROM campaigns")}
    assert other_sender not in ids and archived not in ids
    # Running it again changes nothing.
    await start.campaign_prepare(run_id)
    assert await f.db.pool.fetchval("SELECT count(*) FROM campaigns") == 2
