"""The lead and campaign tools an agent has over MCP, and the service calls behind them.

Real migrations and SQL in a disposable database; no LinkedIn.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock
from uuid import UUID as uuid_of
from uuid import uuid4

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_leads import client, event, lead
from test_linkedin_campaign import MONDAY, TAG, member, sending_on, top_up
from test_linkedin_engagers import fixture
from test_linkedin_per_member import TEAMMATE, add_teammate
from test_people_view import mcp, structured

from tin_lite import campaigns, leads, rb2b
from tin_lite import linkedin_requests as requests
from tin_lite import people_records as records
from tin_lite.mcp_server import ANSWER_BUDGET
from tin_lite.people_records import Value
from tin_lite.people_service import PeopleError

pytestmark = pytest.mark.asyncio

REQUEST = [{"kind": "connection_request", "body": "Hi {first_name}"}]
MESSAGE = [{"kind": "message_after_accept", "body": "How is {company} hiring?"}]


async def call(server, tool, **arguments):
    return structured(await server.call_tool(tool, arguments))


async def made(server, project, name, steps=REQUEST, sender=USER):
    found = await call(
        server, "create_campaign", project_id=project, name=name, sender=sender, steps=steps
    )
    return found["id"]


async def connected(f, record_id, to=USER):
    async with f.db.pool.acquire() as conn:
        await records.set_relationship(
            conn, f.project.id, record_id, to, "connected", set_by="test"
        )


async def queue_request(f, cid, *people):
    """The campaign's connection request to these leads, waiting in its sender's line."""

    async with f.db.pool.acquire() as conn:
        return await requests.sequence_batch(
            conn,
            f.project.id,
            USER,
            campaign_id=cid,
            people=list(people),
            notes={},
            request_id=uuid4(),
            now=MONDAY,
        )


async def test_leads_filter_by_company_and_by_a_visit_since_a_day(collection_db):
    f = await fixture(collection_db)
    one = await lead(f, 1, company="Acme Software")
    two = await lead(f, 2, company="Beta")
    await lead(f, 3, company="acme labs")
    await event(f, one, "visited", days=2)
    await event(f, two, "visited", days=40)
    base = f"/api/projects/{f.project.id}/leads"
    week = (datetime.now(UTC) - timedelta(days=7)).date().isoformat()
    async with client(f) as http:
        found = (await http.get(base, params={"company": "ACME"})).json()
        assert sorted(row["name"] for row in found["leads"]) == ["Person 1", "Person 3"]
        # A percent sign is a character, not a wildcard.
        assert (await http.get(base, params={"company": "%"})).json()["total"] == 0
        recent = (await http.get(base, params={"visited_since": week})).json()
        assert [row["name"] for row in recent["leads"]] == ["Person 1"]
        both = (await http.get(base, params={"visited_since": "2020-01-01"})).json()
        assert both["total"] == 2
        assert (await http.get(base, params={"visited_since": "last week"})).status_code == 422


async def test_list_leads_returns_the_columns_asked_for(collection_db, monkeypatch):
    f = await fixture(collection_db)
    await lead(f, 1, fit=87, company="Acme")
    server = mcp(f, monkeypatch)
    project = str(f.project.id)
    usual = await call(server, "list_leads", project_id=project)
    assert {"id", "name", "company", "status", "fit"} <= set(usual["leads"][0])
    picked = await call(
        server, "list_leads", project_id=project, company="acm", columns=["company", "location"]
    )
    # The id and the name always come; an empty value is left out.
    assert picked["leads"] == [
        {"id": usual["leads"][0]["id"], "name": "Person 1", "company": "Acme"}
    ]
    # Someone the ICP rules out reads apart from someone not rated.
    await lead(f, 2, fit=0, company="Beta")
    await lead(f, 3, company="Gamma")
    rows = (await call(server, "list_leads", project_id=project, columns=["fit"]))["leads"]
    assert [row.get("fit") for row in rows] == [87, 0, None]
    with pytest.raises(ToolError, match="invalid: email isn't a column"):
        await call(server, "list_leads", project_id=project, columns=["email"])
    with pytest.raises(ToolError, match="invalid"):
        await call(server, "list_leads", project_id=project, visited_since="soon")


async def test_get_lead_is_the_pane_and_stays_in_the_answer_budget(collection_db, monkeypatch):
    f = await fixture(collection_db)
    one = await lead(f, 1, fit=74, company="Acme")
    for day in range(1, 160):
        await event(
            f,
            one,
            "visited",
            days=day,
            detail={"pages": [{"path": f"/pricing/{day}" + "x" * 150, "seconds": 30}]},
        )
    server = mcp(f, monkeypatch)
    project = str(f.project.id)
    cid = await made(server, project, "Founders")
    await call(
        server, "add_to_campaign", project_id=project, campaign_id=cid, person_ids=[str(one)]
    )
    found = await call(server, "get_lead", project_id=project, person_id=str(one))
    assert found["name"] == "Person 1" and found["fields"]["fit_score"]["value"] == 74
    assert found["lead"]["status"] == "open"
    assert found["lead"]["campaign"]["name"] == "Founders"
    assert [step["key"] for step in found["lead"]["campaign"]["steps"]][0] == "queued"
    assert "notes_text" not in found
    # The newest visits come, the rest are counted.
    assert found["truncated"]["events"] > 0 and found["events"]
    assert len(json.dumps(found)) < ANSWER_BUDGET * 1.1
    with pytest.raises(ToolError, match="not_found"):
        await call(server, "get_lead", project_id=project, person_id=str(uuid4()))


async def test_update_leads_marks_a_customer_and_keeps_the_reason(collection_db, monkeypatch):
    f = await fixture(collection_db)
    await sending_on(f)
    one = await lead(f, 1)
    two = await lead(f, 2)
    server = mcp(f, monkeypatch)
    project = str(f.project.id)
    cid = await made(server, project, "Founders")
    await call(
        server, "add_to_campaign", project_id=project, campaign_id=cid, person_ids=[str(one)]
    )
    # The campaign's request to them still waits.
    assert await queue_request(f, uuid_of(cid), one)
    marked = await call(
        server, "update_leads", project_id=project, person_ids=[str(one), str(uuid4())],
        customer=True,
    )  # fmt: skip
    assert marked["results"][str(one)] == "a customer now"
    assert marked["done"] == 1 and marked["refused"] == 1
    assert marked["counts"] == {"a customer now": 1, "not in Leads": 1}
    row = await f.db.pool.fetchrow(
        "SELECT value_text, set_by_kind, set_by FROM record_values "
        "WHERE record_id = $1 AND field = 'customer'",
        one,
    )
    # People's own mark: a member's value.
    assert tuple(row) == ("yes", "member", USER)
    # A customer leaves their campaign, and their waiting request doesn't go.
    assert (
        await f.db.pool.fetchval(
            "SELECT end_reason FROM campaign_enrollments WHERE record_id = $1", one
        )
        == "removed_by_member"
    )
    assert (
        await f.db.pool.fetchval("SELECT status FROM linkedin_requests WHERE record_id = $1", one)
        == "declined"
    )
    back = await call(
        server, "add_to_campaign", project_id=project, campaign_id=cid, person_ids=[str(one)]
    )
    assert back["results"] == {str(one): "a customer"}
    unmarked = await call(
        server, "update_leads", project_id=project, person_ids=[str(one)], customer=False
    )
    assert unmarked["results"] == {str(one): "not a customer now"}

    closed = await call(
        server,
        "update_leads",
        project_id=project,
        person_ids=[str(two)],
        status="closed",
        close_reason="lost",
        reason_text="Chose   a competitor in March",
    )
    assert closed["results"] == {str(two): "closed"}
    assert (
        await f.db.pool.fetchval("SELECT status_note FROM records WHERE id = $1", two)
        == "Chose a competitor in March"
    )
    with pytest.raises(ToolError, match="invalid"):
        await call(server, "update_leads", project_id=project, person_ids=[str(two)])


async def test_add_to_campaign_refuses_who_the_sender_cant_reach(collection_db, monkeypatch):
    f = await fixture(collection_db)
    await sending_on(f)
    free = await lead(f, 1)
    asked = await lead(f, 2, tag=TAG)
    closed = await lead(f, 3)
    friend = await lead(f, 4)
    await connected(f, friend)
    server = mcp(f, monkeypatch)
    project = str(f.project.id)
    # Someone on the project already asked Person 2, in a tag campaign.
    tag_campaign = uuid4()
    await top_up(f, tag_campaign)
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'sent', sent_at = $2 WHERE record_id = $1",
        asked,
        MONDAY,
    )
    async with f.db.pool.acquire() as conn:
        await campaigns.adopt(conn, f.project.id, tag_campaign, tag=TAG, member=USER)
        await records.set_lead_status(
            conn, f.project.id, closed, "closed", set_by_kind="member", set_by=USER,
            close_reason="not_a_fit",
        )  # fmt: skip
    added = await call(
        server, "add_people", project_id=project, people=[{"email": "sam@example.test"}]
    )
    no_profile = added["person_ids"][0]
    gone = str(uuid4())

    asks = await made(server, project, "Asks first")
    everyone = [str(free), str(asked), str(closed), str(friend), no_profile, gone]
    answer = await call(
        server,
        "add_to_campaign",
        project_id=project,
        campaign_id=asks,
        person_ids=everyone,
        reason="Hiring engineers this quarter",
    )
    assert answer["results"] == {
        str(free): "enrolled",
        str(asked): "already asked to connect by someone on the project",
        str(closed): "closed",
        # A connection skips the request.
        str(friend): "enrolled",
        no_profile: "no LinkedIn profile",
        gone: "not in Leads",
    }
    assert answer["done"] == 2 and answer["refused"] == 4
    # The dashboard's dropdown and update_leads get the same answer.
    again = await call(
        server, "update_leads", project_id=project, person_ids=[str(asked)], campaign=asks
    )
    assert again["results"] == {str(asked): "already asked to connect by someone on the project"}
    # Person 2 stays where they were.
    assert (
        await f.db.pool.fetchval(
            "SELECT campaign_id FROM campaign_enrollments WHERE record_id = $1 "
            "AND ended_at IS NULL",
            asked,
        )
        == tag_campaign
    )
    assert (
        await f.db.pool.fetchval(
            "SELECT reason FROM campaign_enrollments WHERE record_id = $1 AND ended_at IS NULL",
            free,
        )
        == "Hiring engineers this quarter"
    )

    writes = await made(server, project, "Writes first", MESSAGE)
    moved = await call(
        server,
        "add_to_campaign",
        project_id=project,
        campaign_id=writes,
        person_ids=[str(free), str(friend)],
    )
    assert moved["results"] == {
        str(free): "not a connection of the sender",
        str(friend): "enrolled",
    }
    # A campaign that takes a People tag takes leads by hand too.
    tagged = await call(
        server,
        "add_to_campaign",
        project_id=project,
        campaign_id=str(tag_campaign),
        person_ids=[str(free)],
    )
    assert tagged["results"] == {str(free): "enrolled"}


async def test_a_request_the_move_takes_back_doesnt_stand_in_the_way(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    one = await lead(f, 1)
    async with f.db.pool.acquire() as conn:
        first = await campaigns.create(conn, f.project.id, name="First", sender=USER, member=USER)
        second = await campaigns.create(conn, f.project.id, name="Second", sender=USER, member=USER)
        for cid in (first, second):
            await campaigns.save_steps(conn, f.project.id, cid, REQUEST, member=USER)
        assert await campaigns.enroll(
            conn, f.project.id, first, [one], by_kind="member", by=USER
        ) == {str(one): "enrolled"}
    # The first campaign's request to them waits in the sender's line.
    assert await queue_request(f, first, one)
    assert (
        await f.db.pool.fetchval("SELECT status FROM linkedin_requests WHERE record_id = $1", one)
        == "queued"
    )
    async with f.db.pool.acquire() as conn:
        moved = await campaigns.enroll(conn, f.project.id, second, [one], by_kind="member", by=USER)
        assert moved == {str(one): "enrolled"}
        # Back in the first, whose request was taken back: they can be asked again.
        back = await campaigns.enroll(conn, f.project.id, first, [one], by_kind="member", by=USER)
        assert back == {str(one): "enrolled"}
    assert (
        await f.db.pool.fetchval("SELECT status FROM linkedin_requests WHERE record_id = $1", one)
        == "not_sent"
    )
    # Once the request went out, another campaign can't ask them again; their own can keep them.
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'sent', sent_at = now() WHERE record_id = $1", one
    )
    async with f.db.pool.acquire() as conn:
        refused = await campaigns.enroll(
            conn, f.project.id, second, [one], by_kind="member", by=USER
        )
        assert refused == {str(one): "already asked to connect by someone on the project"}
        await campaigns.leave(conn, f.project.id, [one], "removed_by_member")
        own = await campaigns.enroll(conn, f.project.id, first, [one], by_kind="member", by=USER)
        assert own == {str(one): "enrolled"}


async def test_remove_from_campaign_ends_only_that_campaigns_enrollments(
    collection_db, monkeypatch
):
    f = await fixture(collection_db)
    one = await lead(f, 1)
    two = await lead(f, 2)
    server = mcp(f, monkeypatch)
    project = str(f.project.id)
    first = await made(server, project, "First")
    second = await made(server, project, "Second")
    await call(
        server, "add_to_campaign", project_id=project, campaign_id=first, person_ids=[str(one)]
    )
    await call(
        server, "add_to_campaign", project_id=project, campaign_id=second, person_ids=[str(two)]
    )
    gone = str(uuid4())
    removed = await call(
        server,
        "remove_from_campaign",
        project_id=project,
        campaign_id=first,
        person_ids=[str(one), str(two), gone],
    )
    assert removed["results"] == {
        str(one): "removed",
        str(two): "not in this campaign",
        gone: "not in Leads",
    }
    assert removed["done"] == 1 and removed["refused"] == 2
    rows = await f.db.pool.fetch(
        "SELECT record_id, end_reason FROM campaign_enrollments WHERE project_id = $1",
        f.project.id,
    )
    assert {row["record_id"]: row["end_reason"] for row in rows} == {
        one: "removed_by_member",
        two: None,
    }
    with pytest.raises(ToolError, match="not_found"):
        await call(
            server,
            "remove_from_campaign",
            project_id=project,
            campaign_id=str(uuid4()),
            person_ids=[str(one)],
        )


async def test_a_big_bulk_answer_lists_only_who_was_refused(collection_db, monkeypatch):
    f = await fixture(collection_db)
    one = await lead(f, 1)
    server = mcp(f, monkeypatch)
    project = str(f.project.id)
    cid = await made(server, project, "Founders")
    strangers = [str(uuid4()) for _ in range(999)]
    answer = await call(
        server,
        "add_to_campaign",
        project_id=project,
        campaign_id=cid,
        person_ids=[str(one), *strangers],
    )
    assert answer["counts"] == {"enrolled": 1, "not in Leads": 999}
    assert answer["done"] == 1 and answer["refused"] == 999
    assert str(one) not in answer["results"] and 0 < len(answer["results"]) < 999
    assert "only the leads a change was refused for" in answer["note"]
    assert len(json.dumps(answer)) < ANSWER_BUDGET
    with pytest.raises(ToolError, match="invalid"):
        await call(
            server,
            "add_to_campaign",
            project_id=project,
            campaign_id=cid,
            person_ids=[*strangers, str(one), str(uuid4())],
        )


async def test_list_campaigns_filters_and_a_campaigns_sender_changes_only_untouched(
    collection_db, monkeypatch
):
    f = await fixture(collection_db)
    await add_teammate(f)
    await sending_on(f)
    one = await lead(f, 1)
    server = mcp(f, monkeypatch)
    project = str(f.project.id)
    mine = await made(server, project, "Founders Q1")
    theirs = await made(server, project, "Agencies", sender=TEAMMATE)
    await call(server, "update_campaign", project_id=project, campaign_id=theirs, status="active")

    async def listed(**filters):
        found = await call(server, "list_campaigns", project_id=project, **filters)
        return sorted(c["name"] for c in found["campaigns"])

    assert await listed() == ["Agencies", "Founders Q1"]
    assert await listed(sender=TEAMMATE) == ["Agencies"]
    assert await listed(status="paused") == ["Founders Q1"]
    assert await listed(query="founders") == ["Founders Q1"]
    assert await listed(status="active", sender=USER) == []
    with pytest.raises(ToolError, match="invalid"):
        await listed(status="archived")

    # An active campaign keeps its sender.
    with pytest.raises(ToolError, match="invalid: Pause the campaign"):
        await call(server, "update_campaign", project_id=project, campaign_id=theirs, sender=USER)
    with pytest.raises(ToolError, match="invalid"):
        await call(
            server, "update_campaign", project_id=project, campaign_id=mine, sender="user_nobody"
        )
    handed = await call(
        server, "update_campaign", project_id=project, campaign_id=mine, sender=TEAMMATE
    )
    assert handed["sender_id"] == TEAMMATE
    back = await call(server, "update_campaign", project_id=project, campaign_id=mine, sender=USER)
    assert back["sender_id"] == USER
    # Once a request of the campaign waits or went out, its sender stays.
    await call(
        server, "add_to_campaign", project_id=project, campaign_id=mine, person_ids=[str(one)]
    )
    assert await queue_request(f, uuid_of(mine), one)
    with pytest.raises(ToolError, match="invalid: This campaign already sent or queued"):
        await call(server, "update_campaign", project_id=project, campaign_id=mine, sender=TEAMMATE)
    assert (
        await f.db.pool.fetchval("SELECT sender FROM campaigns WHERE id = $1", uuid_of(mine))
        == USER
    )


async def test_update_sequence_previews_without_saving_and_refuses_a_follow_up_after_a_reply(
    collection_db, monkeypatch
):
    f = await fixture(collection_db)
    one = await lead(f, 1, company="Acme")
    two = await lead(f, 2)
    server = mcp(f, monkeypatch)
    project = str(f.project.id)
    cid = await made(server, project, "Founders")
    steps = [
        {"kind": "connection_request", "body": "Hi {first_name}"},
        {"kind": "message_after_accept", "delay_days": 0, "body": "How is {company} hiring?"},
        {"kind": "follow_up", "delay_days": 3, "only_if_no_reply": True, "body": "Still on?"},
    ]
    # Anyone in People, in the campaign or not.
    preview = await call(
        server,
        "update_sequence",
        project_id=project,
        campaign_id=cid,
        steps=steps,
        preview_person_id=str(one),
    )
    assert preview["saved"] is False and preview["person"]["name"] == "Person 1"
    assert [step["body"] for step in preview["steps"]] == [
        "Hi Person",
        "How is Acme hiring?",
        "Still on?",
    ]
    other = await call(
        server,
        "update_sequence",
        project_id=project,
        campaign_id=cid,
        steps=steps,
        preview_person_id=str(two),
    )
    assert other["steps"][1]["missing"] == ["company"]
    # Nothing was saved.
    read = await call(server, "get_campaign", project_id=project, campaign_id=cid)
    assert [step["kind"] for step in read["steps"]] == ["connection_request"]

    always = [dict(step) for step in steps]
    always[2]["only_if_no_reply"] = False
    for preview_person in (None, str(one)):
        with pytest.raises(ToolError, match="invalid: Step 3: a follow-up only goes"):
            await call(
                server,
                "update_sequence",
                project_id=project,
                campaign_id=cid,
                steps=always,
                **({"preview_person_id": preview_person} if preview_person else {}),
            )
    saved = await call(server, "update_sequence", project_id=project, campaign_id=cid, steps=steps)
    assert [step["only_if_no_reply"] for step in saved["steps"]] == [False, False, True]
    with pytest.raises(PeopleError):
        leads.no_reply_rule([{"kind": "follow_up", "only_if_no_reply": "no"}])


async def test_list_replies_reads_every_campaigns_replies_newest_first(collection_db, monkeypatch):
    f = await fixture(collection_db)
    await sending_on(f)
    one = await lead(f, 1, fit=87, company="Acme", tag=TAG)
    two = await lead(f, 2, fit=74, tag=TAG)
    cid = uuid4()
    await top_up(f, cid)
    async with f.db.pool.acquire() as conn:
        await campaigns.adopt(conn, f.project.id, cid, tag=TAG, member=USER)
    await f.db.pool.execute(
        "UPDATE linkedin_requests SET status = 'accepted', sent_at = $1, settled_at = $1",
        MONDAY,
    )
    for index, hours in ((1, 2), (2, 30)):
        thread = f"2-thread-{index}"
        await f.db.pool.execute(
            """INSERT INTO linkedin_inbox_conversations (project_id, member, conversation_id,
                   url, participants, last_activity_at)
               VALUES ($1, $2, $3, $4, $5::jsonb, $6)""",
            f.project.id,
            USER,
            thread,
            f"https://www.linkedin.com/messaging/thread/{thread}/",
            json.dumps([{"member": member(index)}]),
            MONDAY + timedelta(hours=hours),
        )
        await f.db.pool.execute(
            """INSERT INTO linkedin_inbox_messages (project_id, member, conversation_id,
                   message_id, created_at, direction, body)
               VALUES ($1, $2, $3, 'm1', $4, 'inbound', $5)""",
            f.project.id,
            USER,
            thread,
            MONDAY + timedelta(hours=hours),
            "Happy to talk. " * (200 if index == 1 else 1),
        )
    async with f.db.pool.acquire() as conn:
        await records.set_lead_status(
            conn, f.project.id, one, "handed_over", set_by_kind="member", set_by=USER
        )
    server = mcp(f, monkeypatch)
    project = str(f.project.id)
    found = await call(server, "list_replies", project_id=project)
    assert [row["name"] for row in found["replies"]] == ["Person 2", "Person 1"]
    assert found["total"] == 2 and found["next"] is None
    first = found["replies"][1]
    assert first["person_id"] == str(one) and first["status"] == "handed_over"
    assert first["campaign"] == TAG and first["campaign_id"] == str(cid)
    assert first["thread_url"].endswith("/2-thread-1/")
    assert len(first["reply"]) == 1_500 and first["reply"].endswith("…")
    only = await call(server, "list_replies", project_id=project, campaign_id=str(cid))
    assert only["total"] == 2
    day_two = (MONDAY + timedelta(days=1)).date().isoformat()
    later = await call(server, "list_replies", project_id=project, since=day_two)
    assert [row["name"] for row in later["replies"]] == ["Person 2"]
    handed = await call(server, "list_replies", project_id=project, status="handed_over")
    assert [row["name"] for row in handed["replies"]] == ["Person 1"]
    paged = await call(server, "list_replies", project_id=project, offset=1)
    assert [row["name"] for row in paged["replies"]] == ["Person 1"] and paged["offset"] == 1
    for bad in ({"status": "won"}, {"since": "yesterday"}):
        with pytest.raises(ToolError, match="invalid"):
            await call(server, "list_replies", project_id=project, **bad)
    with pytest.raises(ToolError, match="not_found"):
        await call(server, "list_replies", project_id=project, campaign_id=str(uuid4()))
    assert two


async def test_import_leads_from_a_list_and_from_a_csv_in_files(collection_db, monkeypatch):
    f = await fixture(collection_db)
    known = await lead(f, 1, company="Acme")
    table = (
        "﻿Name,Company,Title,Profile URL,Email,Notes\r\n"
        'Ada Byron,"Engines, Ltd",Founder,https://www.linkedin.com/in/ada-byron/,,met at a fair\r\n'
        ",,,,,\r\n"
        "Person One,Other,,linkedin.com/in/person-1,,\r\n"
        "No Way In,Nowhere,,,,\r\n"
        "Sam Mail,Mail Co,CTO,,sam@mail.test,\r\n"
    ).encode()
    f.storage.repo.edit({"imports/leads.csv": table, "imports/notes.csv": b"a,b\n1,2\n"})
    f.storage.repo.edit({"imports/big.csv": b"email\n" + b"x@example.test\n" * 80_000})
    rows = b"email\n" + b"".join(f"p{n}@example.test\n".encode() for n in range(1_001))
    f.storage.repo.edit({"imports/long.csv": rows})

    async def files(*, repo_id, branch):
        return set(f.storage.repo.trees[f.storage.repo.head]), f.storage.repo.head

    monkeypatch.setattr(f.storage, "list_canonical_files", AsyncMock(side_effect=files))
    server = mcp(f, monkeypatch)
    project = str(f.project.id)
    cid = await made(server, project, "Founders")

    listed = await call(
        server,
        "import_leads",
        project_id=project,
        people=["https://www.linkedin.com/in/grace-h/", {"email": "lin@x.test", "title": "COO"}],
        tags=["fair 2026"],
    )
    assert (listed["added"], listed["matched"], listed["skipped_total"]) == (2, 0, 0)
    assert len(listed["person_ids"]) == 2 and "campaign" not in listed
    assert (
        await f.db.pool.fetchval(
            "SELECT value_text FROM record_values WHERE record_id = $1 AND field = 'position'",
            uuid_of(listed["person_ids"][1]),
        )
        == "COO"
    )

    read = await call(
        server,
        "import_leads",
        project_id=project,
        csv="imports/leads.csv",
        tags=["fair 2026"],
        campaign=cid,
        reason="Met at the fair",
    )
    # Ada and Sam are new, Person 1 is matched by their link and keeps their company.
    assert (read["added"], read["matched"]) == (2, 1)
    assert read["skipped_total"] == 1 and read["skipped"][0]["index"] == 2
    ada, person_one, sam = read["person_ids"]
    assert person_one == str(known)
    values = {
        row["field"]: row["value_text"]
        for row in await f.db.pool.fetch(
            "SELECT field, value_text FROM record_values WHERE record_id = $1", uuid_of(ada)
        )
    }
    assert (values["name"], values["company"], values["position"]) == (
        "Ada Byron",
        "Engines, Ltd",
        "Founder",
    )
    assert (
        await f.db.pool.fetchval(
            "SELECT value_text FROM record_values WHERE record_id = $1 AND field = 'company'",
            known,
        )
        == "Acme"
    )
    assert read["campaign"]["results"] == {
        ada: "enrolled",
        person_one: "enrolled",
        sam: "no LinkedIn profile",
    }
    tagged = await call(server, "list_leads", project_id=project, tag="fair 2026")
    assert tagged["total"] == 5

    refusals = (
        ({"csv": "imports/notes.csv"}, "invalid: The CSV's first row needs"),
        ({"csv": "imports/big.csv"}, "invalid: That file is over 1 MB"),
        ({"csv": "imports/long.csv"}, "invalid: That CSV has over 1,000 rows"),
        ({"csv": "imports/missing.csv"}, "not_found"),
        ({"csv": "../secrets.csv"}, "invalid"),
        ({}, "invalid: Give people or a csv path"),
        ({"csv": "imports/leads.csv", "people": ["linkedin.com/in/x"]}, "invalid"),
        ({"people": ["linkedin.com/in/x"], "campaign": str(uuid4())}, "not_found"),
    )
    for arguments, why in refusals:
        with pytest.raises(ToolError, match=why):
            await call(server, "import_leads", project_id=project, **arguments)
    # A refused import added nobody.
    assert (await call(server, "list_leads", project_id=project, status="all"))["total"] == 5
    assert known


async def test_rb2b_fills_company_staff_and_industry_and_a_members_value_stays(collection_db):
    f = await fixture(collection_db)
    assert rb2b.staff("11-50") == 11 and rb2b.staff("10,001+") == 10_001
    assert rb2b.staff("51 to 200") == 51 and rb2b.staff("250") == 250
    assert rb2b.staff("Unknown") is None and rb2b.staff(None) is None and rb2b.staff("0") is None
    found = rb2b.lead(
        {
            "First Name": "Jane",
            "Company Name": "Acme",
            "Industry": "Software",
            "Employee Count": "11-50",
            "Estimate Revenue": "$5M",
        }
    )
    values = {value.field: value for value in rb2b.person_values(found)}
    assert values["company_staff"].value == 11
    assert values["company_staff"].reason == "From RB2B: 11-50 employees"
    assert values["industry"].value == "Software"
    # Revenue comes as words RB2B estimates; Tin keeps no number it would have to guess.
    assert "company_revenue" not in values
    bare = {value.field for value in rb2b.person_values(rb2b.lead({"First Name": "Jane"}))}
    assert bare == {"name"}

    one = await lead(f, 1)
    async with f.db.pool.acquire() as conn:
        await records.ensure_fields(conn, f.project.id)
        run = str(uuid4())
        await records.set_values(
            conn, f.project.id, one, list(values.values()), set_by_kind="run", set_by=run
        )
        await records.set_by_member(
            conn,
            f.project.id,
            one,
            [Value("company_staff", 80), Value("company_owner", "Founder-owned")],
            member=USER,
        )
        # A later visit's write doesn't replace what the member said.
        await records.set_values(
            conn, f.project.id, one, [Value("company_staff", 11)], set_by_kind="run", set_by=run
        )
        person = await records.person(conn, f.project.id, one, viewer=USER)
    fields = person["fields"]
    assert fields["company_staff"]["value"] == 80 and fields["company_staff"]["by"] == "you"
    assert fields["company_staff"]["previous"] == {
        "value": 11,
        "reason": "From RB2B: 11-50 employees",
    }
    assert fields["industry"]["value"] == "Software"
    assert fields["company_owner"]["value"] == "Founder-owned"
    assert "company_revenue" not in fields
    for key in ("company_staff", "company_revenue", "industry", "company_owner"):
        assert key in records.FIELDS


async def test_pausing_a_campaign_takes_its_waiting_requests_back_without_a_no(collection_db):
    f = await fixture(collection_db)
    await sending_on(f)
    one = await lead(f, 1)
    async with f.db.pool.acquire() as conn:
        cid = await campaigns.create(conn, f.project.id, name="First", sender=USER, member=USER)
        await campaigns.save_steps(conn, f.project.id, cid, REQUEST, member=USER)
        await campaigns.enroll(conn, f.project.id, cid, [one], by_kind="member", by=USER)
    assert await queue_request(f, cid, one)
    async with f.db.pool.acquire() as conn:
        await campaigns.set_status(conn, f.project.id, cid, "paused")
    # `declined` is the member's own no to a person, which keeps them out of the line for good.
    assert (
        await f.db.pool.fetchval("SELECT status FROM linkedin_requests WHERE record_id = $1", one)
        == "not_sent"
    )


async def test_a_campaign_takes_a_rule_over_mcp_and_says_it(collection_db, monkeypatch):
    f = await fixture(collection_db)
    server = mcp(f, monkeypatch)
    project = str(f.project.id)
    found = await call(
        server,
        "create_campaign",
        project_id=project,
        name="Visitors",
        sender=USER,
        steps=[{"kind": "connection_request", "body": ""}],
        rule={"sources": ["site_visit", "profile_view"]},
    )
    assert found["rule"] == {"sources": ["profile_view", "site_visit"], "fit_min": 70.0, "daily": 5}
    assert (
        found["rule_words"]
        == "Takes profile viewers and site visitors with a fit of 70 or more, 5 a day"
    )

    changed = await call(
        server,
        "update_campaign",
        project_id=project,
        campaign_id=found["id"],
        rule={"sources": ["profile_view"], "fit_min": 80, "daily": 2},
    )
    assert changed["rule"] == {"sources": ["profile_view"], "fit_min": 80.0, "daily": 2}
    # A change that names no rule leaves it.
    kept = await call(
        server, "update_campaign", project_id=project, campaign_id=found["id"], name="Lookers"
    )
    assert kept["rule"] == changed["rule"]

    with pytest.raises(ToolError, match="sources"):
        await call(
            server,
            "update_campaign",
            project_id=project,
            campaign_id=found["id"],
            rule={"sources": ["engaged"]},
        )
    cleared = await call(
        server, "update_campaign", project_id=project, campaign_id=found["id"], rule={}
    )
    assert cleared["rule"] is None and cleared["rule_words"] is None
