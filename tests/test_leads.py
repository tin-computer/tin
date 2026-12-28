"""Leads and Campaigns: the list read in SQL, a lead's status, and campaigns with their people.

Real migrations and SQL in a disposable database; no LinkedIn.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_linkedin_campaign import MONDAY, NOTE, TAG, sending_on, tagged, top_up
from test_linkedin_engagers import fixture, member
from test_linkedin_per_member import TEAMMATE, add_teammate

from tin_lite import campaigns
from tin_lite import people_records as records
from tin_lite.auth import AuthContext, require_user
from tin_lite.leads import Leads, _pace, _send_order
from tin_lite.leads_api import router
from tin_lite.people_records import Value

pytestmark = pytest.mark.asyncio


def client(f, user=USER, profiles=None):
    app = FastAPI()
    app.include_router(router)
    app.state.runtime = SimpleNamespace(database=f.db, storage=f.storage)
    if profiles is not None:
        app.state.auth = profiles
    app.dependency_overrides[require_user] = lambda: AuthContext(
        clerk_user_id=user,
        token_type="session_token",  # noqa: S106
    )
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://tin.test")


async def lead(f, index: int, *, fit=None, name=None, company=None, tag=None, **more):
    record_id = await tagged(f, index, fit=fit, tag=tag)
    values = [Value("name", name or f"Person {index}")]
    if company:
        values.append(Value("company", company))
    values += [Value(field, value) for field, value in more.items()]
    async with f.db.pool.acquire() as conn:
        await records.set_values(
            conn, f.project.id, record_id, values, set_by_kind="run", set_by="test"
        )
    return record_id


async def event(f, record_id, kind, *, days=1, detail=None):
    async with f.db.pool.acquire() as conn:
        await records.add_event(
            conn,
            f.project.id,
            record_id,
            kind=kind,
            event_key=f"{kind}:{record_id}:{days}",
            detail=detail or {},
            occurred_at=datetime.now(UTC) - timedelta(days=days),
        )


def names(listed):
    return [row["name"] for row in listed["leads"]]


async def test_leads_list_best_fit_first_then_whoever_engaged_last(collection_db):
    f = await fixture(collection_db)
    await lead(f, 1, fit=45, company="Acme")
    two = await lead(f, 2, fit=87, company="Beta")
    three = await lead(f, 3, fit=87, company="Acme")
    await lead(f, 4)
    await event(f, two, "reacted", days=5)
    await event(f, three, "commented", days=1)
    base = f"/api/projects/{f.project.id}/leads"
    async with client(f) as http:
        listed = (await http.get(base)).json()
        assert names(listed) == ["Person 3", "Person 2", "Person 1", "Person 4"]
        assert listed["total"] == 4 and listed["next"] is None
        first = listed["leads"][0]
        assert first["fit"] == 87 and first["status"] == "open"
        assert first["engaged"].startswith("Commented on") and first["engaged_at"]
        assert first["profile_url"] == "https://www.linkedin.com/in/person-3"
        assert first["source"] and first["campaign"] is None

        # Pages don't overlap, and the total is the same on each.
        page = (await http.get(base, params={"limit": 2})).json()
        rest = (await http.get(base, params={"limit": 2, "offset": page["next"]})).json()
        assert names(page) + names(rest) == names(listed) and rest["total"] == 4
        beyond = (await http.get(base, params={"offset": 40})).json()
        assert beyond["leads"] == [] and beyond["total"] == 4

        found = (await http.get(base, params={"query": "acme"})).json()
        assert names(found) == ["Person 3", "Person 1"]
        assert names((await http.get(base, params={"fit_min": 70})).json()) == [
            "Person 3",
            "Person 2",
        ]
        # 1 to 4 was the scale before: an old link says so instead of listing everyone.
        old = await http.get(base, params={"fit_min": 3})
        assert old.status_code == 422 and "0 to 100" in old.text
        assert (
            names((await http.get(base, params={"engaged": "true", "sort": "engaged"})).json())[0]
            == "Person 3"
        )
        by_name = (await http.get(base, params={"sort": "name", "descending": "true"})).json()
        assert names(by_name)[0] == "Person 4"
        grouped = (await http.get(base, params={"group": "company"})).json()
        assert [row["company"] for row in grouped["leads"]] == ["Acme", "Acme", "Beta", ""]
        # By the day they were added: the newest day first, best fit first within a day.
        for name, days in (("Person 1", 2), ("Person 2", 0), ("Person 3", 2), ("Person 4", 0)):
            await f.db.pool.execute(
                "UPDATE records SET created_at = date_trunc('day', now()) - $2 * interval '1 day'"
                " + interval '1 hour' WHERE id IN (SELECT record_id FROM record_values"
                " WHERE field = 'name' AND value_text = $1)",
                name,
                days,
            )
        by_day = (await http.get(base, params={"group": "added"})).json()
        assert names(by_day) == ["Person 2", "Person 4", "Person 3", "Person 1"]
        assert (await http.get(base, params={"group": "week"})).status_code == 422
        # By source as the list names it: every kind of website visitor is one group.
        for index, source in enumerate(
            ("rb2b", "social.linkedin_engagers", "product.visitor_journeys", "people.crm_sync"),
            start=1,
        ):
            await f.db.pool.execute(
                "UPDATE records SET source = $1 WHERE id = (SELECT record_id FROM record_values "
                "WHERE project_id = $2 AND field = 'name' AND value_text = $3)",
                source,
                f.project.id,
                f"Person {index}",
            )
        by_source = (await http.get(base, params={"group": "source"})).json()["leads"]
        assert [row["source"] for row in by_source] == [
            "CRM",
            "Post engagers",
            "Website visitors",
            "Website visitors",
        ]
        assert (await http.get(base, params={"group": "nope"})).status_code == 422
        assert (await http.get(base, params={"sort": "nope"})).status_code == 422
        assert (await http.get(base, params={"campaign": "nope"})).status_code == 422


async def test_a_company_visit_is_not_the_lead_s_own_engagement(collection_db):
    f = await fixture(collection_db)
    one = await lead(f, 1)
    await event(f, one, "visited", detail={"source": records.COMPANY_VISIT})
    async with client(f) as http:
        row = (await http.get(f"/api/projects/{f.project.id}/leads")).json()["leads"][0]
    assert row["engaged_at"] is None and row["visits"] == 0


async def test_a_member_closes_hands_over_and_reopens_leads(collection_db):
    f = await fixture(collection_db)
    one, two = await lead(f, 1, fit=87), await lead(f, 2, fit=74)
    base = f"/api/projects/{f.project.id}/leads"
    async with client(f) as http:
        # Closing says why.
        refused = await http.patch(base, json={"people": [str(one)], "status": "closed"})
        assert refused.status_code == 422
        closed = await http.patch(
            base,
            json={"people": [str(one)], "status": "closed", "close_reason": "not_a_fit"},
        )
        assert closed.json()["results"] == {str(one): "closed"}
        handed = await http.patch(base, json={"people": [str(two)], "status": "handed_over"})
        assert handed.status_code == 200
        assert (await http.get(base)).json()["leads"] == []
        everyone = (await http.get(base, params={"status": "all", "sort": "status"})).json()
        assert [(r["name"], r["status"], r["close_reason"]) for r in everyone["leads"]] == [
            ("Person 2", "handed_over", None),
            ("Person 1", "closed", "not_a_fit"),
        ]
        card = (await http.get(f"{base}/{one}")).json()
        assert card["status"] == "closed" and card["status_by"] == "you"
        await http.patch(base, json={"people": [str(one)], "status": "open"})
        assert names((await http.get(base)).json()) == ["Person 1"]
    kinds = await f.db.pool.fetch(
        "SELECT detail->>'status' AS status FROM record_events WHERE record_id = $1 "
        "AND kind = 'status_changed' ORDER BY recorded_at",
        one,
    )
    assert [row["status"] for row in kinds] == ["closed", "open"]
    async with client(f) as http:
        # Closed as a customer is the customer mark, and opening them again takes it off.
        bought = {"people": [str(one)], "status": "closed", "close_reason": "customer"}
        assert (await http.patch(base, json=bought)).json()["results"] == {
            str(one): "a customer now"
        }
        card = (await http.get(f"{base}/{one}")).json()
        assert (card["status"], card["close_reason"]) == ("closed", "customer")
        mark = "SELECT value_text FROM record_values WHERE record_id = $1 AND field = 'customer'"
        assert await f.db.pool.fetchval(mark, one) == "yes"
        opened = await http.patch(base, json={"people": [str(one)], "status": "open"})
        assert opened.json()["results"] == {str(one): "open"}
        assert await f.db.pool.fetchval(mark, one) == "no"
    # A status change is not the person doing something.
    row = await f.db.pool.fetchrow("SELECT last_engaged_at FROM records WHERE id = $1", one)
    assert row["last_engaged_at"] is None


async def test_a_campaign_is_made_given_a_sequence_and_people(collection_db):
    f = await fixture(collection_db)
    one, two = await lead(f, 1, fit=87, company="Acme"), await lead(f, 2, fit=74)
    customer = await lead(f, 3, customer="yes")
    base = f"/api/projects/{f.project.id}"
    steps = [
        {"kind": "connection_request", "body": "Hi {first_name}, glad to connect."},
        {"kind": "message_after_accept", "delay_days": 1, "body": "How is {company} hiring?"},
        {"kind": "follow_up", "delay_days": 5, "body": "Still open to a chat, {first_name}?"},
    ]
    async with client(f) as http:
        empty = (await http.get(f"{base}/campaigns")).json()
        assert empty["campaigns"] == [] and [s["id"] for s in empty["senders"]] == [USER]
        made = await http.post(f"{base}/campaigns", json={"name": " Founders  Q1 ", "sender": USER})
        assert made.status_code == 200, made.text
        campaign = made.json()
        assert campaign["name"] == "Founders Q1" and campaign["status"] == "paused"
        cid = campaign["id"]
        again = await http.post(f"{base}/campaigns", json={"name": "founders q1", "sender": USER})
        assert again.status_code == 409
        stranger = await http.post(f"{base}/campaigns", json={"name": "Other", "sender": "nobody"})
        assert stranger.status_code == 422
        # It can't run without a sequence.
        early = await http.patch(f"{base}/campaigns/{cid}", json={"status": "active"})
        assert early.status_code in (409, 422)
        bad = await http.put(
            f"{base}/campaigns/{cid}/sequence",
            json={"steps": [{"kind": "follow_up", "body": "Hi {nickname}"}]},
        )
        assert bad.status_code == 422 and "nickname" in bad.json()["detail"]
        saved = await http.put(f"{base}/campaigns/{cid}/sequence", json={"steps": steps})
        assert saved.status_code == 200, saved.text
        assert [s["kind"] for s in saved.json()["steps"]] == [s["kind"] for s in steps]
        assert saved.json()["steps"][2]["only_if_no_reply"] is True
        # The list draws the sequence as icons: a request with a note, then two messages.
        shape = {"request": True, "note": True, "messages": 2}
        assert saved.json()["sequence"] == shape
        first = (await http.get(f"{base}/campaigns")).json()["campaigns"][0]
        assert first["sequence"] == shape
        # Requests a day: the sender's own cap, the default while they never set one.
        assert first["daily_cap"] == saved.json()["daily_cap"] == 15

        enrolled = await http.post(
            f"{base}/campaigns/{cid}/people",
            json={"people": [str(one), str(two), str(customer), str(uuid4())]},
        )
        results = enrolled.json()["results"]
        assert results[str(one)] == results[str(two)] == "enrolled"
        assert results[str(customer)] == "a customer"
        assert "not in Leads" in results.values()

        preview = await http.post(
            f"{base}/campaigns/{cid}/sequence/preview",
            json={"steps": steps, "person": str(one)},
        )
        filled = preview.json()
        assert filled["person"]["name"] == "Person 1"
        assert filled["steps"][0]["body"] == "Hi Person, glad to connect."
        assert filled["steps"][1]["body"] == "How is Acme hiring?"
        other = await http.post(
            f"{base}/campaigns/{cid}/sequence/preview",
            json={"steps": steps, "person": str(two)},
        )
        assert other.json()["steps"][1]["missing"] == ["company"]

        detail = (await http.get(f"{base}/campaigns/{cid}")).json()
        assert detail["people"] == 2 and detail["sent"] == 0
        # Who waits for their request is numbered in the order the run takes them: best fit
        # first, then who joined first. The list shows them in that order.
        assert [(p["name"], p["order"]) for p in detail["leads"]] == [
            ("Person 1", 1),
            ("Person 2", 2),
        ]
        listed = (await http.get(f"{base}/leads", params={"campaign": cid})).json()
        assert sorted(names(listed)) == ["Person 1", "Person 2"]
        assert listed["leads"][0]["campaign"] == "Founders Q1"
        # The customer isn't a lead any more; closed ones list them.
        none = {"campaign": "none"}
        assert names((await http.get(f"{base}/leads", params=none)).json()) == []
        closed = (await http.get(f"{base}/leads", params={**none, "status": "closed"})).json()
        assert names(closed) == ["Person 3"]
        card = (await http.get(f"{base}/leads/{one}")).json()
        assert card["campaign"]["name"] == "Founders Q1" and card["campaign"]["in_it"] is True
        assert [s["done"] for s in card["campaign"]["steps"]] == [True, False, False, False]

        # Handing a lead over takes them out of their campaign; so does "none".
        await http.patch(f"{base}/leads", json={"people": [str(one)], "status": "handed_over"})
        await http.patch(f"{base}/leads", json={"people": [str(two)], "campaign": "none"})
        after = (await http.get(f"{base}/campaigns/{cid}")).json()
        # The handed-over lead still counts for the campaign; the removed one doesn't.
        assert [p["name"] for p in after["leads"]] == ["Person 1"]
        assert after["leads"][0]["in_it"] is False

        # A description: plain text kept as written, trimmed; "" clears it.
        assert detail["description"] == ""
        words = "Founders in Emre's 2nd degree.\nBest fit first."
        described = await http.patch(f"{base}/campaigns/{cid}", json={"description": f" {words} "})
        assert described.json()["description"] == words
        too_long = await http.patch(f"{base}/campaigns/{cid}", json={"description": "x" * 2001})
        assert too_long.status_code == 422
        cleared = await http.patch(f"{base}/campaigns/{cid}", json={"description": ""})
        assert cleared.json()["description"] == ""
        renamed = await http.patch(f"{base}/campaigns/{cid}", json={"name": "Founders Q2"})
        assert renamed.json()["name"] == "Founders Q2"
        assert (await http.delete(f"{base}/campaigns/{cid}")).status_code == 200
        assert (await http.get(f"{base}/campaigns")).json()["campaigns"] == []
        assert (await http.get(f"{base}/campaigns/{cid}")).status_code == 404
        # Its people are free for another campaign.
        freed = (await http.get(f"{base}/leads", params={"status": "all"})).json()
        assert {row["campaign"] for row in freed["leads"]} == {None}


async def test_a_tag_campaign_shows_as_a_campaign_with_who_it_asked(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    one = await lead(f, 1, fit=87, tag=TAG)
    two = await lead(f, 2, fit=74, tag=TAG)
    shut = await lead(f, 3, fit=87, tag=TAG)
    async with f.db.pool.acquire() as conn:
        await records.set_lead_status(
            conn, f.project.id, shut, "closed", set_by_kind="member", set_by=USER,
            close_reason="dont_contact",
        )  # fmt: skip
    cid = uuid4()
    batch = await top_up(f, cid)
    asked = await f.db.pool.fetch(
        "SELECT record_id FROM linkedin_requests WHERE batch_id = $1", batch["batch_id"]
    )
    # A closed lead is never asked.
    assert {row["record_id"] for row in asked} == {one, two}
    async with f.db.pool.acquire() as conn:
        await campaigns.adopt(conn, f.project.id, cid, tag=TAG, member=USER)
        await campaigns.adopt(conn, f.project.id, cid, tag=TAG, member=USER)
    # The first request went out; the second is still in line.
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'accepted', sent_at = $2, settled_at = $2 "
        "WHERE record_id = $1",
        one,
        MONDAY + timedelta(hours=1),
    )
    base = f"/api/projects/{f.project.id}"
    async with client(f) as http:
        listed = (await http.get(f"{base}/campaigns")).json()["campaigns"]
        assert [(c["name"], c["tag"], c["status"]) for c in listed] == [(TAG, TAG, "active")]
        assert (listed[0]["people"], listed[0]["sent"], listed[0]["accepted"]) == (2, 1, 1)
        assert listed[0]["daily_cap"] == 4
        detail = (await http.get(f"{base}/campaigns/{cid}")).json()
        assert {p["name"]: p["state"] for p in detail["leads"]} == {
            "Person 1": "sent",
            "Person 2": "queued",
        }
        assert detail["steps"][0]["kind"] == "connection_request"
        assert detail["steps"][0]["body"] == NOTE
        # It is a campaign like the others: its words can be changed here, and a closed lead
        # is refused as anywhere.
        refused = await http.post(f"{base}/campaigns/{cid}/people", json={"people": [str(shut)]})
        assert refused.status_code == 200 and "enrolled" not in refused.text
        saved = await http.put(
            f"{base}/campaigns/{cid}/sequence",
            json={"steps": [{"kind": "connection_request", "body": "Hello {first_name}"}]},
        )
        assert saved.status_code == 200
        # Taking the waiting lead out takes their request off the line.
        await http.patch(f"{base}/leads", json={"people": [str(two)], "campaign": "none"})
    status = await f.db.pool.fetchval(
        "SELECT status FROM linkedin_requests WHERE record_id = $1", two
    )
    assert status == "declined"
    async with f.db.pool.acquire() as conn:
        await campaigns.adopt(conn, f.project.id, cid, tag=TAG, member=USER)
    assert (
        await f.db.pool.fetchval(
            "SELECT count(*) FROM campaign_enrollments WHERE record_id = $1 AND ended_at IS NULL",
            two,
        )
        == 0
    )


async def test_a_teammate_reads_the_same_leads_and_an_outsider_none(collection_db):
    f = await fixture(collection_db)
    await add_teammate(f)
    await lead(f, 1)
    base = f"/api/projects/{f.project.id}"
    async with client(f, TEAMMATE) as http:
        assert names((await http.get(f"{base}/leads")).json()) == ["Person 1"]
        assert len((await http.get(f"{base}/campaigns")).json()["senders"]) == 2
    async with client(f, "user_outsider") as http:
        assert (await http.get(f"{base}/leads")).status_code == 404
        assert (await http.get(f"{base}/campaigns")).status_code == 404


async def test_senders_are_the_members_with_a_linkedin_here_told_apart(collection_db, monkeypatch):
    """Work item 107: a person with several Tin accounts on a project read as the same first
    name several times in "Sends from". Only an account that connected its LinkedIn can send,
    and each says which LinkedIn that is."""

    from tin_lite import people_service

    monkeypatch.setattr(people_service, "_names", {})
    f = await fixture(collection_db)
    await add_teammate(f)
    # A second Tin account of the same person, with no LinkedIn on this project.
    await f.db.grant_project_membership(project_id=f.project.id, clerk_user_id="user_second")

    class Profiles:
        async def member_profile(self, member):
            return {"display_name": "Ege Demir"}

    base = f"/api/projects/{f.project.id}/campaigns"
    async with client(f, TEAMMATE, Profiles()) as http:
        senders = (await http.get(base)).json()["senders"]
    assert [(s["id"], s["name"], s["you"]) for s in senders] == [
        (TEAMMATE, "Ege", True),
        (USER, "Ege", False),
    ]
    labels = [s["linkedin"] for s in senders]
    assert all(labels) and len(set(labels)) == 2
    # The account with no LinkedIn sees the same two, and none of them is its own.
    async with client(f, "user_second", Profiles()) as http:
        seen = (await http.get(base)).json()["senders"]
    assert {s["id"] for s in seen} == {USER, TEAMMATE} and not any(s["you"] for s in seen)


async def test_a_campaigns_row_and_page_say_whether_its_senders_daily_run_is_on(collection_db):
    """The list's row carries the same `daily_run` as the campaign's page, so both can say
    that nothing goes out, and so can the answer to resuming a campaign."""

    from test_linkedin_campaign import campaign_run

    f = await fixture(collection_db)
    base = f"/api/projects/{f.project.id}/campaigns"
    async with client(f) as http:
        cid = (await http.post(base, json={"name": "Founders", "sender": USER})).json()["id"]
        steps = [{"kind": "connection_request", "body": ""}]
        assert (await http.put(f"{base}/{cid}/sequence", json={"steps": steps})).status_code == 200
        answer = await http.patch(f"{base}/{cid}", json={"status": "active"})
        assert answer.status_code == 200, answer.text
        resumed = answer.json()
        assert resumed["status"] == "active" and resumed["daily_run"] is None
        assert (await http.get(base)).json()["campaigns"][0]["daily_run"] is None

        run_id = await campaign_run(f, by=USER, tag=TAG, note=NOTE)
        await f.db.pool.execute(
            """INSERT INTO project_workflows
               (id, project_id, workflow_id, definition_commit_sha, name, inputs, input_schema,
                schedule, status, request_id, created_by_clerk_user_id)
               SELECT $1, project_id, workflow_id, $2, 'Run your LinkedIn campaigns',
                      $3::jsonb, '{}'::jsonb, NULL, 'paused', $4, $5
               FROM workflow_runs WHERE id = $6""",
            uuid4(),
            "d" * 40,
            json.dumps({"account": USER}),
            uuid4(),
            USER,
            UUID(str(run_id)),
        )
        row = (await http.get(base)).json()["campaigns"][0]
        page = (await http.get(f"{base}/{cid}")).json()
        assert row["daily_run"] == page["daily_run"]
        assert row["daily_run"]["status"] == "paused" and row["daily_run"]["scheduled"] is False


async def test_a_campaign_says_when_its_sender_turned_linkedin_sending_off(collection_db):
    """With the sender's sending off their run queues nothing, so the campaign says so. A
    sender who never set it isn't off: sending turns on with their first requests."""

    from tin_lite import linkedin_requests as requests

    f = await fixture(collection_db)
    base = f"/api/projects/{f.project.id}/campaigns"

    async def said(http, cid):
        row = (await http.get(base)).json()["campaigns"][0]
        return row["sending_off"], (await http.get(f"{base}/{cid}")).json()["sending_off"]

    async with client(f) as http:
        cid = (await http.post(base, json={"name": "Founders", "sender": USER})).json()["id"]
        assert await said(http, cid) == (False, False)
        await sending_on(f)
        assert await said(http, cid) == (False, False)
        async with f.db.pool.acquire() as conn:
            await requests.set_sending(conn, f.project.id, USER, enabled=False)
        assert await said(http, cid) == (True, True)


async def test_an_agent_runs_leads_and_campaigns_over_mcp(collection_db, monkeypatch):
    from mcp.server.mcpserver.exceptions import ToolError
    from test_people_view import mcp, structured

    from tin_lite.mcp_server import ANSWER_BUDGET

    f = await fixture(collection_db)
    one = await lead(f, 1, fit=87, company="Acme")
    for index in range(2, 60):
        await lead(f, index, fit=45, company="Long company name " * 8)
    server = mcp(f, monkeypatch)
    project = str(f.project.id)

    listed = structured(await server.call_tool("list_leads", {"project_id": project}))
    assert listed["total"] == 59 and listed["leads"][0]["name"] == "Person 1"
    assert listed["next"] == len(listed["leads"])
    assert len(str(listed)) < ANSWER_BUDGET * 1.2
    made = structured(
        await server.call_tool(
            "create_campaign",
            {
                "project_id": project,
                "name": "Founders",
                "sender": USER,
                "steps": [{"kind": "connection_request", "body": "Hi {first_name}"}],
            },
        )
    )
    assert made["status"] == "paused" and made["steps"][0]["body"] == "Hi {first_name}"
    changed = structured(
        await server.call_tool(
            "update_leads",
            {
                "project_id": project,
                "person_ids": [str(one)],
                "campaign": made["id"],
                "reason": "Commented on a post about hiring",
            },
        )
    )
    assert changed["results"] == {str(one): "enrolled"}
    found = structured(
        await server.call_tool("get_campaign", {"project_id": project, "campaign_id": made["id"]})
    )
    assert [p["name"] for p in found["leads"]] == ["Person 1"] and found["next"] is None
    assert "replies" not in found
    saved = structured(
        await server.call_tool(
            "update_sequence",
            {
                "project_id": project,
                "campaign_id": made["id"],
                "steps": [
                    {"kind": "connection_request", "body": ""},
                    {"kind": "follow_up", "delay_days": 4, "body": "Still interested?"},
                ],
            },
        )
    )
    assert [s["kind"] for s in saved["steps"]] == ["connection_request", "follow_up"]
    with pytest.raises(ToolError, match="invalid"):
        await server.call_tool(
            "update_leads", {"project_id": project, "person_ids": [str(one)], "status": "closed"}
        )
    await server.call_tool(
        "update_leads",
        {
            "project_id": project,
            "person_ids": [str(one)],
            "status": "closed",
            "close_reason": "dont_contact",
            "note": "Asked not to be contacted",
        },
    )
    campaigns_now = structured(await server.call_tool("list_campaigns", {"project_id": project}))
    assert campaigns_now["campaigns"][0]["people"] == 1
    gone = structured(
        await server.call_tool(
            "update_campaign",
            {"project_id": project, "campaign_id": made["id"], "status": "archived"},
        )
    )
    assert gone == {"archived": True}


async def test_a_lead_shows_how_close_the_team_is_and_who_they_know_in_common(collection_db):
    from tin_lite import record_degrees

    f = await fixture(collection_db)
    near, far = await lead(f, 1, fit=45), await lead(f, 2, fit=87)
    await lead(f, 3, fit=74)
    async with f.db.pool.acquire() as conn:
        await record_degrees.set_degree(
            conn,
            f.project.id,
            near,
            USER,
            2,
            source="profile_read",
            mutual_count=12,
            mutuals=[{"name": "Mark Metzgar"}],
        )
        await record_degrees.set_degree(conn, f.project.id, far, USER, 3, source="profile_read")
    base = f"/api/projects/{f.project.id}/leads"
    async with client(f) as http:
        listed = (await http.get(base, params={"sort": "degree"})).json()
        assert names(listed) == ["Person 1", "Person 2", "Person 3"]
        first = listed["leads"][0]
        assert first["degree"] == 2 and first["via"] == "2nd · via Mark Metzgar and 11 others"
        assert listed["leads"][2]["degree"] is None and listed["leads"][2]["via"] == ""
        assert names((await http.get(base, params={"degree": 3})).json()) == ["Person 2"]
        assert (await http.get(base, params={"degree": 4})).status_code == 422
        card = (await http.get(f"{base}/{near}")).json()
        assert [(d["degree"], d["via"]) for d in card["degrees"]] == [
            (2, "2nd · via Mark Metzgar and 11 others")
        ]


async def test_a_good_fit_who_shows_interest_is_a_lead_and_the_rest_are_prospects(collection_db):
    from tin_lite import people_intent

    f = await fixture(collection_db)
    keen, quiet = await lead(f, 1, fit=74), await lead(f, 2, fit=87)
    weak = await lead(f, 3, fit=45)
    now = datetime.now(UTC)
    async with f.db.pool.acquire() as conn:
        for n, who in enumerate((keen, keen, weak, weak)):
            await records.add_event(
                conn,
                f.project.id,
                who,
                kind="visited",
                event_key=f"posthog:session-{n}",
                occurred_at=now - timedelta(days=n % 2 + 1),
                detail={
                    "source": "posthog",
                    "session_id": f"session-{n}",
                    "active_seconds": 80,
                    "open_seconds": 300,
                    "stops": [
                        {"path": "/pricing", "seconds": 60, "scroll": 95},
                        {"path": "/blog/a", "seconds": 20, "scroll": 30},
                    ],
                },
            )
        await people_intent.refresh(conn, f.project.id, [keen, quiet, weak])
    base = f"/api/projects/{f.project.id}/leads"
    async with client(f) as http:
        listed = (await http.get(base, params={"sort": "intent"})).json()
        rows = {row["name"]: row for row in listed["leads"]}
        # Two visits, one to a buying page (30), yesterday (9 of 9 for recency).
        assert rows["Person 1"]["intent"] == 39 and rows["Person 2"]["intent"] == 0
        assert rows["Person 1"]["intent_reason"].startswith("Visited 2 times, last on ")
        assert "read /pricing" in rows["Person 1"]["intent_reason"]
        assert {name: row["stage"] for name, row in rows.items()} == {
            "Person 1": "lead",
            "Person 2": "prospect",
            "Person 3": "prospect",
        }
        assert names(listed)[-1] == "Person 2"
        assert names((await http.get(base, params={"stage": "lead"})).json()) == ["Person 1"]
        others = (await http.get(base, params={"stage": "prospect"})).json()
        assert names(others) == ["Person 2", "Person 3"]
        assert (await http.get(base, params={"stage": "hot"})).status_code == 422
        found = (await http.get(base, params={"intent_min": 10, "sort": "name"})).json()
        assert names(found) == ["Person 1", "Person 3"]
        assert (await http.get(base, params={"intent_min": 100})).status_code == 422
        shown = (await http.get(f"{base}/{keen}")).json()["engagement"]
        assert shown["visits"] == 2
        assert shown["active_seconds"] == 160 and shown["buying_pages"] == ["/pricing"]
        assert (shown["pages_read_to_end"], shown["pages_read"]) == (1, 2)
        assert (await http.get(f"{base}/{quiet}")).json()["engagement"] is None


async def test_a_row_says_what_its_icons_and_optional_columns_show(collection_db):
    f = await fixture(collection_db)
    one, two = await lead(f, 1, fit=87), await lead(f, 2, fit=74)
    search = {"kind": "organic", "label": "Google search", "detail": ""}
    await event(f, one, "visited", days=3, detail={"source": "posthog", "channel": search})
    await event(f, one, "visited", days=1, detail={"source": "posthog"})
    await f.db.pool.execute(
        "INSERT INTO record_identifiers (project_id, kind, value, record_id) "
        "VALUES ($1, 'email', 'one@example.com', $2)",
        f.project.id,
        one,
    )
    base = f"/api/projects/{f.project.id}/leads"
    async with client(f) as http:
        first, second = (await http.get(base)).json()["leads"]
        assert (first["visits"], first["has_email"]) == (2, True) and first["last_visit"]
        assert (second["visits"], second["has_email"], second["last_visit"]) == (0, False, None)
        assert first["campaign_tag"] is False
        # A project whose People keeps neither field shows empty cells, and still sorts.
        assert first["company_size"] == first["industry"] == ""
        assert first["icp"] == ""
        for key in ("company_size", "industry", "icp"):
            assert (await http.get(base, params={"sort": key})).status_code == 200
        for key, kind, label in (
            ("company_staff", "text", "Company size"),
            ("industry", "text", "Industry"),
            ("icp", "text", "ICP"),
        ):
            await f.db.pool.execute(
                "INSERT INTO record_fields (project_id, key, type, label, built_in) "
                "VALUES ($1, $2, $3, $4, true) ON CONFLICT DO NOTHING",
                f.project.id,
                key,
                kind,
                label,
            )
        async with f.db.pool.acquire() as conn:
            for record_id, field, text, number in (
                (one, "company_staff", "11-50", None),
                (two, "company_staff", None, 1200.0),
                (one, "industry", "Software", None),
                (one, "icp", "ICP 2: agencies", None),
                (two, "icp", "ICP 1: founders", None),
            ):
                await conn.execute(
                    "INSERT INTO record_values (project_id, record_id, field, value_text, "
                    "value_number, set_by_kind, set_by) VALUES ($1, $2, $3, $4, $5, 'run', 't')",
                    f.project.id,
                    record_id,
                    field,
                    text,
                    number,
                )
        by_size = (await http.get(base, params={"sort": "company_size"})).json()["leads"]
        assert [(r["name"], r["company_size"]) for r in by_size] == [
            ("Person 2", "1,200"),
            ("Person 1", "11-50"),
        ]
        by_industry = (await http.get(base, params={"sort": "industry"})).json()["leads"]
        assert [r["industry"] for r in by_industry] == ["Software", ""]
        by_icp = (await http.get(base, params={"sort": "icp"})).json()["leads"]
        assert [r["icp"] for r in by_icp] == ["ICP 1: founders", "ICP 2: agencies"]
        # The pane names how a visit arrived, where the visit says.
        card = (await http.get(f"{base}/{one}")).json()
        assert [visit["source"] for visit in card["visit_sources"]] == ["Google search"]
        assert card["source"]


async def test_closing_a_lead_keeps_the_reason_a_member_wrote(collection_db):
    f = await fixture(collection_db)
    one = await lead(f, 1, fit=87)
    base = f"/api/projects/{f.project.id}/leads"
    async with client(f) as http:
        closed = await http.patch(
            base,
            json={
                "people": [str(one)],
                "status": "closed",
                "close_reason": "excluded_company",
                "note": "  A competitor   of ours ",
            },
        )
        assert closed.json()["results"] == {str(one): "closed"}
        row = (await http.get(base, params={"status": "closed"})).json()["leads"][0]
        assert row["close_reason"] == "excluded_company"
        assert row["status_note"] == "A competitor of ours"
        card = (await http.get(f"{base}/{one}")).json()
        assert card["status_note"] == "A competitor of ours" and card["status_by"] == "you"


async def test_a_step_still_to_come_shows_the_day_it_is_planned_for():
    from tin_lite.leads import _steps

    now = datetime(2026, 12, 10, 9, tzinfo=UTC)
    day = timedelta(days=1)
    asks = [
        {"kind": "connection_request", "delay_days": None, "body": "Hi"},
        {"kind": "message_after_accept", "delay_days": 2, "body": "Thanks"},
        {"kind": "follow_up", "delay_days": 5, "body": "Still there?"},
    ]
    asked = {
        "enrolled_at": now - 3 * day,
        "queued_at": now - 3 * day,
        "request_status": "sent",
        "sent_at": now - 2 * day,
        "settled_at": None,
        "relationship": None,
        "message_times": None,
        "replied_at": None,
    }

    def read(steps):
        return {s["key"]: (s["done"], s["planned"], s["at"]) for s in steps}

    # A request nobody answered yet: the message after it has no day.
    waiting = read(_steps(asked, asks, now))
    assert waiting["sent"] == (True, False, now - 2 * day)
    assert waiting["followed_up"] == (False, False, None)
    assert waiting["replied"] == (False, False, None)
    accepted = {
        **asked,
        "request_status": "accepted",
        "settled_at": now - day,
        "relationship": "connected",
    }
    # Accepted yesterday with two days to wait: tomorrow, as a day rather than an hour.
    tomorrow = datetime(2026, 12, 11, 12, tzinfo=UTC)
    assert read(_steps(accepted, asks, now))["followed_up"] == (False, True, tomorrow)
    # Someone already connected gets the first message when they join: overdue reads today,
    # and the follow-up its days after that.
    known = {**asked, "request_status": None, "sent_at": None, "relationship": "connected"}
    direct = read(_steps(known, asks[1:], now))
    assert direct["sent"] == (False, True, now)
    assert direct["followed_up"] == (False, True, now + 5 * day)
    # A lead who left, or a paused campaign, plans nothing.
    assert read(_steps(accepted))["followed_up"] == (False, False, None)


async def test_a_campaign_s_people_show_their_degree_with_its_sender(collection_db):
    from tin_lite import record_degrees

    f = await fixture(collection_db)
    one, two = await lead(f, 1, fit=87, company="Acme"), await lead(f, 2, fit=74)
    async with f.db.pool.acquire() as conn:
        await record_degrees.set_degree(
            conn,
            f.project.id,
            one,
            USER,
            2,
            source="profile_read",
            mutual_count=3,
            mutuals=[{"name": "Mark Metzgar"}],
        )
    base = f"/api/projects/{f.project.id}"
    steps = [
        {"kind": "connection_request", "body": "Hi {first_name}"},
        {"kind": "message_after_accept", "delay_days": 1, "body": "How is {company}?"},
    ]
    async with client(f) as http:
        made = await http.post(
            f"{base}/campaigns", json={"name": "Intros", "sender": USER, "steps": steps}
        )
        cid = made.json()["id"]
        await http.post(f"{base}/campaigns/{cid}/people", json={"people": [str(one), str(two)]})
        people = {p["name"]: p for p in (await http.get(f"{base}/campaigns/{cid}")).json()["leads"]}
        near = people["Person 1"]
        assert (near["degree"], near["via"]) == (2, "2nd · via Mark Metzgar and 2 others")
        assert near["degree_of"] is None
        assert (people["Person 2"]["degree"], people["Person 2"]["via"]) == (None, "")
        # The sequence previews as the next lead due when nobody is named.
        preview = await http.post(f"{base}/campaigns/{cid}/sequence/preview", json={"steps": steps})
        shown = preview.json()
        assert shown["person"]["name"] in people and len(shown["people"]) == 2
        # A row's "Remove from campaign" is the leads change with no campaign.
        gone = await http.patch(f"{base}/leads", json={"people": [str(two)], "campaign": "none"})
        assert gone.json()["results"] == {str(two): "no campaign"}
        left = (await http.get(f"{base}/campaigns/{cid}")).json()["leads"]
        assert [p["name"] for p in left] == ["Person 1"]


async def test_the_campaigns_list_counts_as_each_campaign_s_page_does(collection_db):
    """The list reads every campaign's people in one query (`campaigns.people_of`); its
    people, states and first replies are the ones each campaign's page reads, and its numbers
    are those of the people it lists."""

    f = await fixture(collection_db)
    await sending_on(f, daily_cap=25)
    people = [await lead(f, i, fit=87, tag=TAG) for i in range(1, 7)]
    cid = uuid4()
    await top_up(f, cid)
    async with f.db.pool.acquire() as conn:
        await campaigns.adopt(conn, f.project.id, cid, tag=TAG, member=USER)
    sent_at = MONDAY + timedelta(hours=1)
    for record_id, status in zip(
        people, ("accepted", "sent", "accepted", "queued", "accepted", "sent"), strict=True
    ):
        await f.db.pool.execute(
            "UPDATE linkedin_requests SET status = $2, "
            "sent_at = CASE WHEN $2 <> 'queued' THEN $3::timestamptz END, "
            "settled_at = CASE WHEN $2 = 'accepted' THEN $3::timestamptz END "
            "WHERE record_id = $1",
            record_id,
            status,
            sent_at,
        )

    async def said(cid_, index, body, when, *, group=False, slug=None, by_member=True):
        person = {"member": member(index) if by_member else None, "slug": slug or f"person-{index}"}
        await f.db.pool.execute(
            """INSERT INTO linkedin_inbox_conversations (project_id, member, conversation_id,
                   url, group_chat, participants, last_activity_at)
               VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7)""",
            f.project.id,
            USER,
            cid_,
            f"https://www.linkedin.com/messaging/thread/{cid_}/",
            group,
            json.dumps([person, {"member": member(998), "slug": "other"}] if group else [person]),
            when,
        )
        await f.db.pool.execute(
            """INSERT INTO linkedin_inbox_messages (project_id, member, conversation_id,
                   message_id, created_at, direction, body)
               VALUES ($1, $2, $3, $4, $5, 'inbound', $6)""",
            f.project.id,
            USER,
            cid_,
            f"m-{cid_}",
            when,
            body,
        )

    later = sent_at + timedelta(days=1)
    await said("t1", 1, "Happy to talk", later)
    # Matched by slug alone, written in other case.
    await said("t2", 2, "Sure", later, slug="Person-2", by_member=False)
    # The accepted request's note shows as their message: not a reply.
    await said("t3", 3, f"  {NOTE} ", later)
    # A group chat is not a reply, nor a message from before the request went out.
    await said("t5", 5, "Hi all", later, group=True)
    await said("t6", 6, "Earlier", sent_at - timedelta(days=1))
    async with f.db.pool.acquire() as conn:
        await campaigns.leave(conn, f.project.id, [people[2]], "handed_over")
        other = await campaigns.create(conn, f.project.id, name="Plain", sender=USER, member=USER)
        await campaigns.save_steps(
            conn, f.project.id, other, [{"kind": "connection_request", "body": ""}], member=USER
        )
        extra = [await lead(f, i, fit=74) for i in (7, 8)]
        await campaigns.enroll(conn, f.project.id, other, extra, by_kind="member", by=USER)
        empty = await campaigns.create(conn, f.project.id, name="Empty", sender=USER, member=USER)

    def seen(rows):
        return sorted(
            (str(r["record_id"]), r["state"], r["replied_at"], r["reply_body"], r["reply_url"])
            for r in rows
        )

    async with f.db.pool.acquire() as conn:
        together = await campaigns.people_of(conn, f.project.id, [cid, other, empty])
        listed = {}
        for campaign_id in (cid, other, empty):
            alone = await campaigns.people(conn, f.project.id, campaign_id)
            assert seen([r for r in together if r["campaign_id"] == campaign_id]) == seen(alone)
            listed[str(campaign_id)] = alone
    base = f"/api/projects/{f.project.id}"
    async with client(f) as http:
        rows = (await http.get(f"{base}/campaigns")).json()["campaigns"]
        assert {row["id"]: row["people"] for row in rows} == {
            str(cid): 6,
            str(other): 2,
            str(empty): 0,
        }
        for row in rows:
            mine = listed[row["id"]]
            assert row["people"] == len(mine)
            assert row["sent"] == sum(p["state"] != "queued" for p in mine)
            assert row["replied"] == sum(p["state"] == "replied" for p in mine)
            page = (await http.get(f"{base}/campaigns/{row['id']}")).json()
            keys = ("people", "sent", "accepted", "acceptance", "replied", "reply")
            assert {key: page[key] for key in keys} == {key: row[key] for key in keys}
        assert {row["id"]: row["replied"] for row in rows}[str(cid)] == 2
    replies = await Leads(f.db, f.storage).replies(f.project.id, USER)
    assert sorted(row["reply"] for row in replies["replies"]) == ["Happy to talk", "Sure"]


async def test_a_campaign_s_header_says_its_pace_and_when_the_last_request_goes():
    start = datetime(2026, 12, 19, 14, tzinfo=UTC)
    run = {"status": "active", "scheduled": True, "next_run_at": start}
    request = [{"kind": "connection_request", "body": ""}]
    waiting = [{"ended_at": None, "state": "queued"}] * 1151
    done = [{"ended_at": None, "state": "sent"}, {"ended_at": start, "state": "queued"}]
    active = {"status": "active"}
    # 1,151 people at 10 a day: 116 days of sending, the last on Apr 13.
    pace = _pace(active, request, waiting + done, 10, run)
    assert pace == {
        "waiting": 1151,
        "daily": 10,
        "from": start,
        "ends": datetime(2027, 4, 13, 14, tzinfo=UTC),
    }
    assert _pace(active, request, done, 10, run)["ends"] is None
    # Nothing goes out: paused, no daily run, a paused run, or no request in the sequence.
    assert _pace({"status": "paused"}, request, waiting, 10, run) is None
    assert _pace(active, request, waiting, 10, None) is None
    assert _pace(active, request, waiting, 10, {**run, "status": "paused"}) is None
    message = [{"kind": "message_after_accept", "body": "Hi"}]
    assert _pace(active, message, waiting, 10, run) is None


async def test_the_send_order_is_best_fit_first_then_who_joined_first():
    start = datetime(2026, 12, 18, tzinfo=UTC)

    def person(key, fit, minutes, state="queued", ended=None):
        return {
            "enrollment_id": key,
            "fit": fit,
            "enrolled_at": start + timedelta(minutes=minutes),
            "state": state,
            "ended_at": ended,
        }

    people = [
        person("a", 3, 0),
        person("b", 4, 5),
        person("c", None, 1),
        person("d", 4, 2),
        person("e", 4, 0, state="sent"),
        person("f", 4, 0, ended=start),
    ]
    assert _send_order(people) == {"d": 1, "b": 2, "a": 3, "c": 4}
