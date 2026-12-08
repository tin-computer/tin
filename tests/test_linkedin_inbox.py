"""Reading a member's LinkedIn inbox: reader, workflow, Postgres store, Files and MCP tool.

All conversations, people, messages and credentials here are synthetic fixtures.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError
from temporalio import activity
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Worker
from test_connection_collection import ACTOR, USER, session_envelope
from test_connection_collection import collection_db as collection_db
from test_linkedin_engagement import OWNER, me, no_wait
from test_linkedin_engagers import fixture

from tin_lite import linkedin_inbox as reader
from tin_lite import linkedin_inbox_store as store
from tin_lite.connection_collection import CollectionError
from tin_lite.linkedin_inbox_activities import LinkedInInboxActivities
from tin_lite.linkedin_session import validate_session
from tin_lite.mcp_server import create_mcp_app
from tin_lite.workflows import LinkedInInboxWorkflow

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
OTHER_ID = "ACoAAOther0001" + "x" * 18
SECOND_ID = "ACoAAOther0002" + "y" * 18


def _ms(dt: datetime) -> int:
    return int(dt.timestamp() * 1000)


def _member_entities(member_id: str, first: str, last: str, *, slug: str, headline: str):
    mini_urn = f"urn:li:fs_miniProfile:{member_id}"
    mm_urn = f"urn:li:fs_messagingMember:{member_id}"
    return mm_urn, [
        {
            "entityUrn": mini_urn,
            "firstName": first,
            "lastName": last,
            "publicIdentifier": slug,
            "occupation": headline,
        },
        {
            "entityUrn": mm_urn,
            "*miniProfile": mini_urn,
        },
    ]


def _conversation_payload(entries: list[dict]) -> dict:
    """Build normalized Voyager JSON for /voyager/api/messaging/conversations."""
    included = []
    refs = []
    self_mm, self_ents = _member_entities(
        OWNER, "Ada", "Owner", slug="owner", headline="Founder at Tin"
    )
    included.extend(self_ents)
    for entry in entries:
        conv_urn = entry.get("urn") or f"urn:li:fs_conversation:{entry['id']}"
        part_refs = [self_mm]
        for person in entry.get("participants", []):
            mm_urn, ents = _member_entities(
                person["id"],
                person["first"],
                person["last"],
                slug=person["slug"],
                headline=person.get("headline", ""),
            )
            included.extend(ents)
            part_refs.append(mm_urn)
        conv_obj = {
            "entityUrn": conv_urn,
            "lastActivityAt": entry["last_activity_ms"],
            "unreadCount": entry.get("unread_count", 0),
            "read": entry.get("read", entry.get("unread_count", 0) == 0),
            "muted": entry.get("muted", False),
            "groupChat": entry.get("group_chat", False),
            "*participants": part_refs,
        }
        if entry.get("title"):
            conv_obj["title"] = entry["title"]
        included.append(conv_obj)
        refs.append(conv_urn)
    return {"data": {"*elements": refs}, "included": included}


def _events_payload(conv_id: str, messages: list[dict]) -> dict:
    """Build normalized Voyager JSON for /voyager/api/messaging/conversations/<id>/events."""
    included = []
    refs = []
    for index, msg in enumerate(messages):
        sender = msg.get("sender")
        from_ref = None
        if sender is not None:
            from_ref, ents = _member_entities(
                sender["id"],
                sender["first"],
                sender["last"],
                slug=sender["slug"],
                headline=sender.get("headline", ""),
            )
            included.extend(ents)
        ev_urn = f"urn:li:fs_event:({conv_id},{msg.get('id', f'm-{index}')})"
        content = msg.get("content")
        if content is None:
            inner = {"attributedBody": {"text": msg["body"]}}
            if msg.get("subject"):
                inner["subject"] = msg["subject"]
            if msg.get("attachments"):
                inner["attachments"] = msg["attachments"]
            content = {"com.linkedin.voyager.messaging.event.MessageEvent": inner}
        ev_obj = {
            "entityUrn": ev_urn,
            "createdAt": msg["created_ms"],
            "subtype": msg.get("subtype", "MEMBER_TO_MEMBER"),
            "eventContent": content,
        }
        if from_ref is not None:
            ev_obj["*from"] = from_ref
        included.append(ev_obj)
        refs.append(ev_urn)
    return {"data": {"*elements": refs}, "included": included}


def test_conversations_page_parses_normalized_and_msg_urns_and_excludes_self():
    payload = _conversation_payload(
        [
            {
                "id": "2-conv-one",
                "last_activity_ms": _ms(NOW - timedelta(hours=2)),
                "unread_count": 2,
                "participants": [
                    {
                        "id": OTHER_ID,
                        "first": "Grace",
                        "last": "Hopper",
                        "slug": "grace-hopper",
                        "headline": "VP Engineering",
                    }
                ],
            },
            {
                "id": "2-conv-two",
                "urn": f"urn:li:msg_conversation:(urn:li:fsd_profile:{OWNER},2-conv-two)",
                "last_activity_ms": _ms(NOW - timedelta(days=3)),
                "title": "Launch planning",
                "group_chat": True,
                "participants": [
                    {"id": OTHER_ID, "first": "Grace", "last": "Hopper", "slug": "grace-hopper"},
                    {"id": SECOND_ID, "first": "Alan", "last": "Turing", "slug": "alan-turing"},
                ],
            },
        ]
    )
    # Add one malformed entry to verify skipped counting without failing the page.
    payload["data"]["*elements"].append("urn:li:fs_conversation:missing")

    items, skipped, oldest = reader.conversations_page(payload, profile_id=OWNER)
    assert skipped == 1
    assert len(items) == 2
    assert oldest == _ms(NOW - timedelta(days=3))
    first = items[0][1]
    assert first["id"] == "2-conv-one"
    assert first["url"] == "https://www.linkedin.com/messaging/thread/2-conv-one/"
    assert first["unread_count"] == 2 and first["read"] is False and first["group_chat"] is False
    assert [p["name"] for p in first["participants"]] == ["Grace Hopper"]
    assert first["participants"][0]["url"] == "https://www.linkedin.com/in/grace-hopper/"
    second = items[1][1]
    assert second["id"] == "2-conv-two" and second["group_chat"] is True
    assert second["title"] == "Launch planning"
    assert len(second["participants"]) == 2

    with pytest.raises(CollectionError, match="unsupported_contract"):
        reader.conversations_page({"data": {"unexpected": True}})


def test_events_page_parses_directions_attachments_and_skips_empty_system_events():
    conv_id = "2-conv-one"
    payload = _events_payload(
        conv_id,
        [
            {
                "id": "m-2",
                "created_ms": _ms(NOW - timedelta(hours=1)),
                "body": "Sounds great, let's talk Thursday.",
                "sender": {"id": OWNER, "first": "Ada", "last": "Owner", "slug": "owner"},
            },
            {
                "id": "m-1",
                "created_ms": _ms(NOW - timedelta(hours=3)),
                "body": "Hey Ada, saw your post!",
                "subject": "Quick question",
                "subtype": "INMAIL",
                "attachments": [
                    {
                        "name": "deck.pdf",
                        "mediaType": "application/pdf",
                        "reference": "https://www.linkedin.com/dms/deck.pdf?sig=1",
                    }
                ],
                "sender": {
                    "id": OTHER_ID,
                    "first": "Grace",
                    "last": "Hopper",
                    "slug": "grace-hopper",
                },
            },
            {
                "id": "m-sys",
                "created_ms": _ms(NOW - timedelta(hours=4)),
                "body": "",
                "content": {"com.linkedin.voyager.messaging.event.ParticipantChangeEvent": {}},
            },
        ],
    )
    items, oldest, raw_count = reader.events_page(payload, profile_id=OWNER)
    assert raw_count == 3
    assert len(items) == 2
    assert oldest == _ms(NOW - timedelta(hours=4))
    assert items[0][1]["direction"] == "outbound"
    assert items[0][1]["sender"]["member"] == OWNER
    assert items[1][1]["direction"] == "inbound"
    assert items[1][1]["subject"] == "Quick question"
    assert items[1][1]["subtype"] == "INMAIL"
    assert items[1][1]["attachments"] == [
        {
            "name": "deck.pdf",
            "media_type": "application/pdf",
            "url": "https://www.linkedin.com/dms/deck.pdf",
        }
    ]


async def test_read_conversations_stops_at_14_day_cutoff():
    session = validate_session(session_envelope())
    since_ms = reader.since_timestamp_ms(14, now=NOW)
    seen_before = []

    def respond(request):
        if request.url.path == "/voyager/api/me":
            return httpx.Response(200, json=me())
        assert request.url.path == reader.CONVERSATIONS_PATH
        assert request.url.params["keyVersion"] == "LEGACY_INBOX"
        before = request.url.params.get("createdBefore")
        seen_before.append(before)
        if before is None:
            return httpx.Response(
                200,
                json=_conversation_payload(
                    [
                        {
                            "id": "2-recent-1",
                            "last_activity_ms": _ms(NOW - timedelta(days=1)),
                            "participants": [
                                {"id": OTHER_ID, "first": "Grace", "last": "H", "slug": "grace"}
                            ],
                        },
                        {
                            "id": "2-recent-2",
                            "last_activity_ms": _ms(NOW - timedelta(days=10)),
                            "participants": [
                                {"id": SECOND_ID, "first": "Alan", "last": "T", "slug": "alan"}
                            ],
                        },
                    ]
                ),
            )
        return httpx.Response(
            200,
            json=_conversation_payload(
                [
                    {
                        "id": "2-too-old",
                        "last_activity_ms": _ms(NOW - timedelta(days=20)),
                        "participants": [
                            {"id": OTHER_ID, "first": "Old", "last": "Thread", "slug": "old"}
                        ],
                    }
                ]
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await reader.read_conversations(
            session, ACTOR, client=client, since_ms=since_ms, gap=(0, 0), sleep=no_wait, now=NOW
        )
    assert [c["id"] for c in result["conversations"]] == ["2-recent-1", "2-recent-2"]
    assert result["pages"] == 2
    assert result["next_before"] is None
    assert seen_before == [None, str(_ms(NOW - timedelta(days=10)))]


async def test_read_messages_filters_window_orders_chronologically_and_isolates_bad_thread():
    session = validate_session(session_envelope())
    since_ms = reader.since_timestamp_ms(14, now=NOW)

    def respond(request):
        if request.url.path == "/voyager/api/me":
            return httpx.Response(200, json=me())
        if request.url.path.endswith("/2-conv-good/events"):
            return httpx.Response(
                200,
                json=_events_payload(
                    "2-conv-good",
                    [
                        {
                            "id": "m-new",
                            "created_ms": _ms(NOW - timedelta(hours=2)),
                            "body": "Second message",
                            "sender": {
                                "id": OWNER,
                                "first": "Ada",
                                "last": "Owner",
                                "slug": "owner",
                            },
                        },
                        {
                            "id": "m-old-in-window",
                            "created_ms": _ms(NOW - timedelta(days=5)),
                            "body": "First message",
                            "sender": {
                                "id": OTHER_ID,
                                "first": "Grace",
                                "last": "H",
                                "slug": "grace",
                            },
                        },
                        {
                            "id": "m-outside-window",
                            "created_ms": _ms(NOW - timedelta(days=30)),
                            "body": "Ancient message",
                            "sender": {
                                "id": OTHER_ID,
                                "first": "Grace",
                                "last": "H",
                                "slug": "grace",
                            },
                        },
                    ],
                ),
            )
        if request.url.path.endswith("/2-conv-broken/events"):
            return httpx.Response(500, text="oops")
        raise AssertionError(f"Unexpected path {request.url.path}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        result = await reader.read_messages(
            session,
            ACTOR,
            client=client,
            conversation_ids=["2-conv-good", "2-conv-broken"],
            since_ms=since_ms,
            gap=(0, 0),
            sleep=no_wait,
            now=NOW,
        )
    by_id = {c["id"]: c for c in result["conversations"]}
    assert [m["body"] for m in by_id["2-conv-good"]["messages"]] == [
        "First message",
        "Second message",
    ]
    assert by_id["2-conv-good"]["unread"] is None
    assert by_id["2-conv-broken"]["unread"] == "cloud_failed"

    # Rate limit aborts the whole batch immediately.
    def respond_429(request):
        if request.url.path == "/voyager/api/me":
            return httpx.Response(200, json=me())
        return httpx.Response(429, json={})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond_429)) as client:
        with pytest.raises(CollectionError, match="rate_limited"):
            await reader.read_messages(
                session,
                ACTOR,
                client=client,
                conversation_ids=["2-conv-good"],
                since_ms=since_ms,
                gap=(0, 0),
                sleep=no_wait,
                now=NOW,
            )


def test_store_options_and_render_produce_json_and_markdown():
    assert store.options({}) == 14
    assert store.options({"days": 7}) == 7
    assert store.options({"days": 999}) == store.DAYS_MAX
    assert store.options({"days": True}) == 14

    since = NOW - timedelta(days=14)
    rendered = store.render(
        [
            {
                "id": "2-conv-1",
                "url": "https://www.linkedin.com/messaging/thread/2-conv-1/",
                "title": None,
                "group_chat": False,
                "unread_count": 1,
                "read": False,
                "muted": False,
                "last_activity_at": NOW.isoformat(),
                "participants": [
                    {
                        "member": OTHER_ID,
                        "slug": "grace",
                        "name": "Grace Hopper",
                        "headline": "VP Engineering",
                        "url": "https://www.linkedin.com/in/grace/",
                    }
                ],
                "messages": [
                    {
                        "id": "m-1",
                        "created_at": (NOW - timedelta(hours=1)).isoformat(),
                        "direction": "inbound",
                        "sender": {"name": "Grace Hopper"},
                        "subject": None,
                        "body": "Let's catch up next week.",
                        "subtype": "MEMBER_TO_MEMBER",
                        "attachments": [],
                    }
                ],
            }
        ],
        run_id=uuid4(),
        days=14,
        since=since,
        notes={"conversations": 1, "messages": 1, "days": 14},
        now=NOW,
    )
    payload = json.loads(rendered["inbox.json"])
    assert payload["schema"] == store.SCHEMA
    assert payload["days"] == 14
    assert len(payload["conversations"]) == 1
    assert "# Your LinkedIn inbox, 8 December 2026" in rendered["inbox.md"]
    assert "Grace Hopper" in rendered["inbox.md"]
    assert "1 unread" in rendered["inbox.md"]
    assert "Let's catch up next week." in rendered["inbox.md"]


async def test_inbox_workflow_loops_conversations_and_messages_then_publishes():
    published = {}
    conv_calls = []
    msg_calls = []

    @activity.defn(name="linkedin_inbox_prepare")
    async def prepare(run_id: str) -> dict:
        return {"days": 14, "since": (NOW - timedelta(days=14)).isoformat()}

    @activity.defn(name="linkedin_inbox_conversations")
    async def conversations(control: dict) -> dict:
        conv_calls.append(control["read"])
        return {
            "outcome": "read",
            "reason": None,
            "conversations": 2,
            "new": 2,
            "skipped": 0,
            "pages": 1,
            "more": control["read"] == 0,
        }

    @activity.defn(name="linkedin_inbox_messages")
    async def messages(control: dict) -> dict:
        msg_calls.append(control["read"])
        return {
            "outcome": "read",
            "reason": None,
            "synced": 2,
            "failed": 0,
            "messages": 5,
            "more": False,
        }

    @activity.defn(name="linkedin_inbox_publish")
    async def publish(control: dict) -> None:
        published.update(control)

    @activity.defn(name="linkedin_inbox_failure")
    async def failure(argument) -> None:
        raise AssertionError(f"Unexpected failure: {argument}")

    async with await WorkflowEnvironment.start_time_skipping() as env:
        async with Worker(
            env.client,
            task_queue="inbox-test",
            workflows=[LinkedInInboxWorkflow],
            activities=[prepare, conversations, messages, publish, failure],
        ):
            await env.client.execute_workflow(
                LinkedInInboxWorkflow.run,
                str(uuid4()),
                id=f"inbox-{uuid4()}",
                task_queue="inbox-test",
            )
    assert conv_calls == [0, 1]
    assert msg_calls == [0]
    assert published["days"] == 14
    assert published["notes"]["conversations"] == 4
    assert published["notes"]["messages"] == 5


async def test_mcp_read_linkedin_inbox_returns_filtered_messages_and_checks_membership(monkeypatch):
    project_id = uuid4()
    token = SimpleNamespace(subject=USER, scopes=["openid"], client_id="test-client")
    monkeypatch.setattr("tin_lite.mcp_server.get_access_token", lambda: token)

    stored_convs = [
        {
            "conversation_id": "2-conv-1",
            "url": "https://www.linkedin.com/messaging/thread/2-conv-1/",
            "title": None,
            "group_chat": False,
            "unread_count": 1,
            "read": False,
            "muted": False,
            "participants": json.dumps(
                [{"member": OTHER_ID, "name": "Grace Hopper", "headline": "VP Eng"}]
            ),
            "last_activity_at": NOW - timedelta(hours=2),
            "messages_read_at": NOW - timedelta(hours=1),
        },
        {
            "conversation_id": "2-conv-2",
            "url": "https://www.linkedin.com/messaging/thread/2-conv-2/",
            "title": "Design sync",
            "group_chat": False,
            "unread_count": 0,
            "read": True,
            "muted": False,
            "participants": json.dumps(
                [{"member": SECOND_ID, "name": "Alan Turing", "headline": "Researcher"}]
            ),
            "last_activity_at": NOW - timedelta(days=2),
            "messages_read_at": NOW - timedelta(hours=1),
        },
    ]
    stored_msgs = [
        {
            "conversation_id": "2-conv-1",
            "message_id": "m-1",
            "created_at": NOW - timedelta(hours=2),
            "direction": "inbound",
            "sender": json.dumps({"member": OTHER_ID, "name": "Grace Hopper"}),
            "subject": None,
            "body": "Interested in trying Tin for our team.",
            "subtype": "MEMBER_TO_MEMBER",
            "attachments": json.dumps([]),
        }
    ]

    class FakeConn:
        async def fetch(self, sql, *args):
            if "FROM linkedin_inbox_conversations" in sql:
                unread_only = args[3]
                return [c for c in stored_convs if not unread_only or c["unread_count"] > 0]
            if "FROM linkedin_inbox_messages" in sql:
                conv_ids = set(args[2])
                return [m for m in stored_msgs if m["conversation_id"] in conv_ids]
            raise AssertionError(sql)

        async def fetchval(self, sql, *args):
            if "MAX(last_seen_at)" in sql:
                return NOW - timedelta(minutes=15)
            raise AssertionError(sql)

    class FakePool:
        @asynccontextmanager
        async def acquire(self):
            yield FakeConn()

    async def access(*, project_id, clerk_user_id, conn=None):
        return clerk_user_id in {USER, "user_teammate"}

    db = SimpleNamespace(
        has_project_access=AsyncMock(side_effect=access),
        record_tin_user=AsyncMock(),
        record_mcp_usage=AsyncMock(),
        pool=FakePool(),
    )
    runtime = SimpleNamespace(database=db)
    settings = SimpleNamespace(
        switchboard_public_url="https://tin.test",
        clerk_frontend_api_url="https://clerk.tin.test",
        billing_enabled=False,
    )
    server, _ = create_mcp_app(settings=settings, auth=SimpleNamespace(), runtime=lambda: runtime)
    tools = {t.name: t for t in await server.list_tools()}
    assert "read_linkedin_inbox" in tools
    assert tools["read_linkedin_inbox"].annotations.read_only_hint is True

    result = (
        await server.call_tool("read_linkedin_inbox", {"project_id": str(project_id)})
    ).structured_content
    assert result["days"] == 14
    assert result["account"] == USER and result["you"] is True
    assert result["last_synced_at"] == (NOW - timedelta(minutes=15)).isoformat()
    assert [c["id"] for c in result["conversations"]] == ["2-conv-1", "2-conv-2"]
    assert result["conversations"][0]["messages"][0]["body"] == (
        "Interested in trying Tin for our team."
    )

    filtered = (
        await server.call_tool(
            "read_linkedin_inbox",
            {"project_id": str(project_id), "query": "trying tin", "unread_only": True},
        )
    ).structured_content
    assert [c["id"] for c in filtered["conversations"]] == ["2-conv-1"]

    # Teammate on the project is allowed; outsider is rejected.
    teammate_res = (
        await server.call_tool(
            "read_linkedin_inbox",
            {"project_id": str(project_id), "account": "user_teammate", "days": 7},
        )
    ).structured_content
    assert teammate_res["account"] == "user_teammate" and teammate_res["you"] is False
    assert teammate_res["days"] == 7

    with pytest.raises(ToolError, match="isn't a member of this project"):
        await server.call_tool(
            "read_linkedin_inbox",
            {"project_id": str(project_id), "account": "user_outsider"},
        )


async def test_inbox_activities_end_to_end_and_incremental_sync(collection_db):
    f = await fixture(collection_db)
    workflow_id = await f.db.pool.fetchval("SELECT id FROM workflows WHERE key=$1", store.KEY)
    if workflow_id is None:
        workflow_id = store.WORKFLOW_ID
        await f.db.pool.execute(
            """INSERT INTO workflows
            (id,key,title,executor,definition_repo_id,definition_path,current_commit_sha,
             version_label,definition)
            VALUES ($1,$2,'Read your LinkedIn inbox',$2,'registry/workflows','inbox.json',$3,
             '1.0.0','{}')""",
            workflow_id,
            store.KEY,
            "a" * 40,
        )

    async def start_run(*, days=14):
        run_id = uuid4()
        await f.db.pool.execute(
            """INSERT INTO workflow_runs
            (id,project_id,workflow_id,executor,definition_commit_sha,temporal_workflow_id,
             thread_id,generation,fencing_token,status,lease_active,started_by_clerk_user_id,input)
            VALUES ($1,$2,$3,$4,$5,$6,$6,1,1,'pending',false,$7,$8::jsonb)""",
            run_id,
            f.project.id,
            workflow_id,
            store.KEY,
            "a" * 40,
            f"inbox-{run_id}",
            USER,
            json.dumps({"project_id": str(f.project.id), "days": days}),
        )
        return str(run_id)

    now = datetime.now(UTC)
    fetched_message_batches = []

    class FakeCloud:
        async def engagement(self, conn, *, execution_key, run_id, session, packet, seconds=270):
            if packet["kind"] == "linkedin_inbox_conversations":
                return {
                    "conversations": [
                        {
                            "id": "2-conv-1",
                            "url": "https://www.linkedin.com/messaging/thread/2-conv-1/",
                            "title": None,
                            "group_chat": False,
                            "unread_count": 1,
                            "read": False,
                            "muted": False,
                            "participants": [
                                {
                                    "member": OTHER_ID,
                                    "slug": "grace",
                                    "name": "Grace Hopper",
                                    "headline": "VP Eng",
                                    "url": "https://www.linkedin.com/in/grace/",
                                }
                            ],
                            "last_activity_at": (now - timedelta(hours=1)).isoformat(),
                        }
                    ],
                    "pages": 1,
                    "skipped": 0,
                    "next_before": None,
                    "read_at": now.isoformat(),
                }
            assert packet["kind"] == "linkedin_inbox_messages"
            fetched_message_batches.append(list(packet["conversation_ids"]))
            return {
                "conversations": [
                    {
                        "id": "2-conv-1",
                        "messages": [
                            {
                                "id": "m-1",
                                "created_at": (now - timedelta(hours=1)).isoformat(),
                                "direction": "inbound",
                                "sender": {
                                    "member": OTHER_ID,
                                    "slug": "grace",
                                    "name": "Grace Hopper",
                                    "headline": "VP Eng",
                                    "url": "https://www.linkedin.com/in/grace/",
                                },
                                "subject": None,
                                "body": "Hello from DB test!",
                                "subtype": "MEMBER_TO_MEMBER",
                                "attachments": [],
                            }
                        ],
                        "truncated": False,
                        "unread": None,
                    }
                ],
                "read_at": now.isoformat(),
            }

    activities = LinkedInInboxActivities(
        database=f.db,
        storage=f.storage,
        settings=f.store.settings,
        cloud=FakeCloud(),
        cipher=f.cipher,
        router=None,
    )

    run1 = await start_run(days=14)
    window = await activities.inbox_prepare(run1)
    r_conv = await activities.inbox_conversations(
        {"run_id": run1, "read": 0, "since": window["since"]}
    )
    assert r_conv["conversations"] == 1 and r_conv["new"] == 1 and r_conv["more"] is False
    r_msg = await activities.inbox_messages({"run_id": run1, "read": 0, "since": window["since"]})
    assert r_msg["synced"] == 1 and r_msg["messages"] == 1 and r_msg["more"] is False
    await activities.inbox_publish(
        {
            "run_id": run1,
            "notes": {"conversations": 1, "messages": 1, "failed": 0},
            "days": window["days"],
            "since": window["since"],
        }
    )
    assert fetched_message_batches == [["2-conv-1"]]

    # Verify stored rows are readable via inbox_conversations for MCP/publish.
    async with f.db.pool.acquire() as conn:
        convs = await store.inbox_conversations(
            conn,
            project_id=f.project.id,
            member=USER,
            since=now - timedelta(days=14),
        )
    assert len(convs) == 1
    assert convs[0]["messages"][0]["body"] == "Hello from DB test!"

    # Second run with no new activity skips refetching messages for 2-conv-1.
    run2 = await start_run(days=14)
    window2 = await activities.inbox_prepare(run2)
    await activities.inbox_conversations({"run_id": run2, "read": 0, "since": window2["since"]})
    r_msg2 = await activities.inbox_messages({"run_id": run2, "read": 0, "since": window2["since"]})
    assert r_msg2["synced"] == 0 and r_msg2["more"] is False
    assert len(fetched_message_batches) == 1
    assert isinstance(UUID(run1), UUID)
