"""LinkedIn posting slots: approved posts queued in order, each slot posting the next one as
the member who queued it or passing without a run, and the first comment that goes with it."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import httpx
import pytest
from test_linkedin_publish import (
    DRAFT_PATH,
    PAGE,
    activities,
    admission,
    draft,
    put,
    runs,
)
from test_linkedin_publish import quick_settle as quick_settle
from test_private_workflows import ACTOR, app, mcp, structured
from test_procedure_publication import publication_db as publication_db

from tin_lite import linkedin_slots
from tin_lite.activities import TinActivities
from tin_lite.catalog import BUILTIN_WORKFLOWS
from tin_lite.integrations import IntegrationAuthorizationError
from tin_lite.linkedin_posts import LinkedInPosts, validate_draft
from tin_lite.run_service import start_workflow_run
from tin_lite.schedules import WorkflowSchedule
from tin_lite.workflow_inputs import WorkflowInputError, normalize_workflow_inputs

COMMENT = "Explore Tin: https://tin.computer/"


def batch(*, first_comment=COMMENT, text="Exact approved text", target=PAGE["urn"]):
    value = draft(text=text, target=target)
    post = {**value["posts"][0], "first_comment": first_comment}
    second = {**post, "id": "p2", "text": "The second post", "first_comment": ""}
    return {**value, "posts": [post, second]}


async def fixture(db, monkeypatch, *, slots_at: datetime | None = None):
    f = await admission(db)
    slots = next(item for item in BUILTIN_WORKFLOWS if item.key == linkedin_slots.KEY)
    await db.upsert_registry_workflow(
        workflow_id=slots.id,
        key=slots.key,
        title=slots.title,
        description=slots.description,
        executor=slots.key,
        definition_repo_id="registry/workflows",
        definition_path=slots.definition_path,
        current_commit_sha="d" * 40,
        version_label=slots.version_label,
        definition=slots.definition,
    )
    f.server = mcp(f, monkeypatch, ACTOR)
    f.client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app(f)), base_url="https://tin.test"
    )
    f.base = f"/api/projects/{f.project.id}/linkedin"
    f.configured = None
    if slots_at is not None:
        f.configured = await save_slots(f, slots_at)
    f.common = TinActivities(
        database=f.db,
        storage=f.storage,
        sandboxes=None,
        settings=f.settings,
        integrations=f.runtime.integrations,
        temporal=SimpleNamespace(
            get_schedule_handle=Mock(return_value=SimpleNamespace(pause=AsyncMock()))
        ),
    )
    return f


async def save_slots(f, next_run_at):
    workflow = await f.db.get_workflow(linkedin_slots.WORKFLOW_ID)
    schedule = WorkflowSchedule.model_validate(
        {**linkedin_slots.DEFAULT_SCHEDULE, "timezone": "Europe/Istanbul"}
    )
    configured = await f.db.create_project_workflow(
        project_id=f.project.id,
        workflow_id=workflow.id,
        definition_commit_sha="d" * 40,
        name="LinkedIn posting slots",
        inputs=normalize_workflow_inputs(
            schema=workflow.definition["input_schema"], project_id=f.project.id, inputs={}
        ),
        input_schema=workflow.definition["input_schema"],
        schedule=schedule.model_dump(mode="json"),
        request_id=uuid4(),
        created_by_clerk_user_id=ACTOR,
        pinned_definition=workflow.definition,
    )
    return await f.db.project_workflow_synced(
        project_workflow_id=configured.id,
        temporal_schedule_id=f"tin-lite-project-workflow:{configured.id}",
        next_run_at=next_run_at,
    )


def occurrence(configured, name="slot-1"):
    return {
        "project_workflow_id": str(configured.id),
        "scheduled_for": datetime.now(UTC).isoformat(),
        "occurrence_id": name,
    }


async def queue(f, *post_ids):
    return await f.client.post(
        f.base + "/queue", json={"path": DRAFT_PATH, "post_ids": list(post_ids or ["p1"])}
    )


def posts_of(n, *, target=PAGE["urn"]):
    value = batch(target=target)
    first = value["posts"][0]
    return {
        **value,
        "posts": [
            {**first, "id": f"p{i}", "text": f"Post {i} of {n}", "first_comment": ""}
            for i in range(1, n + 1)
        ],
    }


def queued(response):
    return [item["post_id"] for item in response.json()["queue"]]


async def reader_saves(f, value):
    """Save the batch as the reader does, through the project file service."""

    async def commit(*, changes, **_):
        f.storage.repo.edit({item["path"]: item["content"].encode() for item in changes})
        return SimpleNamespace(revision=f.storage.repo.head)

    f.runtime.project_files = SimpleNamespace(commit=commit)
    read = await f.client.get(f.base + "/drafts", params={"path": DRAFT_PATH})
    saved = await f.client.put(
        f.base + "/drafts",
        json={
            "path": DRAFT_PATH,
            "expected_revision": read.json()["revision"],
            "request_id": str(uuid4()),
            "draft": value,
        },
    )
    assert saved.status_code == 200, saved.text


async def events(f, kind):
    return await f.db.pool.fetch(
        "SELECT summary FROM activity_events WHERE project_id=$1 AND event_type=$2",
        f.project.id,
        kind,
    )


def test_a_first_comment_keeps_linkedins_comment_limit():
    assert validate_draft(batch())["posts"][0]["first_comment"] == COMMENT
    # Drafts written before first comments still read: the field is optional.
    assert validate_draft(draft())["posts"][0]["first_comment"] == ""
    validate_draft(batch(first_comment="a" * 1250))
    with pytest.raises(ValueError, match="1,250"):
        validate_draft(batch(first_comment="a" * 1251))
    with pytest.raises(ValueError, match="control characters"):
        validate_draft(batch(first_comment="a\x07b"))


@pytest.mark.asyncio
async def test_the_first_comment_is_previewed_approved_and_sent(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch)
    put(f, batch())
    posts = LinkedInPosts(f.runtime, f.settings)
    async with f.client:
        preview = await f.client.post(
            f.base + "/preview", json={"path": DRAFT_PATH, "post_id": "p1"}
        )
        assert preview.json()["first_comment"] == COMMENT
        # A post without one keeps the snapshot, and so the approval, it had before.
        bare = await posts.snapshot(f.project.id, ACTOR, DRAFT_PATH, "p2")
        assert "first_comment" not in bare
        published = await f.client.post(
            f.base + "/publish",
            json={"preview_token": preview.json()["preview_token"], "request_id": str(uuid4())},
        )
        assert published.status_code == 200, published.text
    posting = f.runtime.integrations.linkedin_posting
    await activities(f.db, f.storage, posting).execute(published.json()["run_id"])
    assert posting.zernio.posts[0]["first_comment"] == COMMENT
    run = await f.db.get_run(UUID(published.json()["run_id"]))
    report = f.storage.repo.trees[f.storage.repo.head][run.artifact_path][1].decode()
    assert "## First comment" in report and COMMENT in report


@pytest.mark.asyncio
async def test_zernio_gets_the_first_comment_on_the_linkedin_entry():
    from test_linkedin_publish import POST_ID, reply, zernio_client

    bodies = []

    def handler(request):
        bodies.append(json.loads(request.content))
        return reply(200, {"post": {"_id": POST_ID, "status": "pending", "platforms": []}})

    client, zernio = zernio_client(handler)
    async with client:
        send = dict(account_id=PAGE["id"], text="Exact text", media=[], idempotency_key="k")
        await zernio.create_post(**send, first_comment=COMMENT)
        await zernio.create_post(**send)
    assert bodies[0]["platforms"] == [
        {
            "platform": "linkedin",
            "accountId": PAGE["id"],
            "platformSpecificData": {"firstComment": COMMENT},
        }
    ]
    assert bodies[1]["platforms"] == [{"platform": "linkedin", "accountId": PAGE["id"]}]


@pytest.mark.asyncio
async def test_approved_posts_queue_in_order_with_slots(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch)
    put(f, posts_of(4))
    async with f.client:
        early = await queue(f, "p1")
        assert early.status_code == 409 and "posting slots" in early.json()["detail"]
        f.configured = await save_slots(f, datetime.now(UTC) + timedelta(days=1))
        first = await queue(f, "p3", "p1")
        assert first.status_code == 200, first.text
        assert queued(first) == ["p3", "p1"]
        head = first.json()["queue"][0]
        assert head["title"] == "Post 3 of 4" and head["account"]["urn"] == PAGE["urn"]
        assert head["queued_by_you"] is True
        # Each post names the slot it goes out at, one slot after another.
        times = [item["at"] for item in first.json()["queue"]]
        assert times[0] == f.configured.next_run_at.isoformat() and times[1] > times[0]
        assert first.json()["slots"]["schedule"]["weekdays"] == [
            "monday",
            "tuesday",
            "wednesday",
            "thursday",
            "friday",
        ]
        # A post already queued keeps its place; new ones go after.
        second = await queue(f, "p1", "p2")
        assert queued(second) == ["p3", "p1", "p2"]
        # The reader and MCP show the queue from any batch.
        read = await f.client.get(f.base + "/drafts", params={"path": DRAFT_PATH})
        assert queued(read) == ["p3", "p1", "p2"]
        listed = structured(
            await f.server.call_tool("read_linkedin_queue", {"project_id": str(f.project.id)})
        )
        assert [item["post_id"] for item in listed["queue"]] == ["p3", "p1", "p2"]
        added = structured(
            await f.server.call_tool(
                "queue_linkedin_posts",
                {"project_id": str(f.project.id), "path": DRAFT_PATH, "post_ids": ["p4"]},
            )
        )
        assert [item["post_id"] for item in added["queue"]] == ["p3", "p1", "p2", "p4"]
        removed = await f.client.delete(
            f.base + "/queue", params={"path": DRAFT_PATH, "post_id": "p1"}
        )
        assert queued(removed) == ["p3", "p2", "p4"]
        emptied = structured(
            await f.server.call_tool(
                "remove_from_linkedin_queue", {"project_id": str(f.project.id)}
            )
        )
        assert emptied["queue"] == []
    # Queueing approves; only a slot posts.
    assert await runs(f) == 0


@pytest.mark.asyncio
async def test_a_post_that_cant_go_out_is_refused_by_name(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    value = posts_of(2)
    value["posts"][1] = {**value["posts"][1], "readiness": "needs_asset"}
    put(f, value)
    async with f.client:
        refused = await queue(f, "p1", "p2")
        assert refused.status_code == 409
        assert refused.json()["detail"].startswith("Post p2:")
        # Nothing from a refused request is queued.
        assert queued(await f.client.get(f.base + "/queue")) == []
        missing = await queue(f, "p7")
        assert missing.status_code == 404
        # A post already on LinkedIn isn't queued again.
        assert (await queue(f, "p1")).status_code == 200
        dispatched = await f.common.dispatch_scheduled_workflow(occurrence(f.configured))
        posting = f.runtime.integrations.linkedin_posting
        await activities(f.db, f.storage, posting).execute(dispatched["run_id"])
        again = await queue(f, "p1")
        assert again.status_code == 409 and "already on LinkedIn" in again.json()["detail"]


@pytest.mark.asyncio
async def test_a_slot_with_an_empty_queue_passes_without_a_run(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    async with f.client:
        assert await f.common.dispatch_scheduled_workflow(occurrence(f.configured)) == {}
    assert await runs(f) == 0
    saved = await f.db.get_project_workflow(f.configured.id)
    assert saved.status == "active" and saved.next_run_at > datetime.now(UTC)


@pytest.mark.asyncio
async def test_each_slot_posts_the_next_queued_post_as_the_member_who_queued_it(
    publication_db, monkeypatch
):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    value = batch()
    put(f, value)
    posting = f.runtime.integrations.linkedin_posting
    work = activities(f.db, f.storage, posting)
    async with f.client:
        assert queued(await queue(f, "p1", "p2")) == ["p1", "p2"]
        dispatched = await f.common.dispatch_scheduled_workflow(occurrence(f.configured))
        # A retried activity finds the run it started.
        again = await f.common.dispatch_scheduled_workflow(occurrence(f.configured))
        assert again == dispatched
        run = await f.db.get_run(UUID(dispatched["run_id"]))
        assert dispatched["executor"] == "social.linkedin_publish"
        assert run.started_by_clerk_user_id == ACTOR and run.trigger_source == "schedule"
        assert run.project_workflow_id is None
        await work.execute(dispatched["run_id"])
        assert posting.zernio.posts[0]["first_comment"] == COMMENT
        # Once out, it leaves the queue; a retry of the same slot never posts the next one.
        assert queued(await f.client.get(f.base + "/queue")) == ["p2"]
        assert await f.common.dispatch_scheduled_workflow(occurrence(f.configured)) == {}
        second = await f.common.dispatch_scheduled_workflow(occurrence(f.configured, "slot-2"))
        await work.execute(second["run_id"])
        assert queued(await f.client.get(f.base + "/queue")) == []
        assert await f.common.dispatch_scheduled_workflow(occurrence(f.configured, "slot-3")) == {}
    assert [post["text"] for post in posting.zernio.posts] == [
        "Exact approved text",
        "The second post",
    ]
    assert await runs(f) == 2


@pytest.mark.asyncio
async def test_a_queued_post_saved_in_the_reader_is_queued_as_saved(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch())
    posting = f.runtime.integrations.linkedin_posting
    async with f.client:
        assert queued(await queue(f, "p1", "p2")) == ["p1", "p2"]
        edited = batch(text="Edited after queueing")
        edited["posts"][1] = {**edited["posts"][1], "readiness": "needs_evidence"}
        await reader_saves(f, edited)
        # The edited post keeps its place; the one no longer ready leaves, saying why.
        assert queued(await f.client.get(f.base + "/queue")) == ["p1"]
        assert len(await events(f, "linkedin_queue_left")) == 1
        # A change made outside the reader doesn't reach the queue: it posts what was queued.
        put(f, batch(text="Changed by a commit"))
        dispatched = await f.common.dispatch_scheduled_workflow(occurrence(f.configured))
        await activities(f.db, f.storage, posting).execute(dispatched["run_id"])
    assert [post["text"] for post in posting.zernio.posts] == ["Edited after queueing"]


@pytest.mark.asyncio
async def test_a_failed_slot_keeps_the_post_first_for_the_next_slot(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch())
    posting = f.runtime.integrations.linkedin_posting
    async with f.client:
        assert (await queue(f, "p1", "p2")).status_code == 200
        posting.connected = False
        first = await f.common.dispatch_scheduled_workflow(occurrence(f.configured))
        work = activities(f.db, f.storage, posting)
        with pytest.raises(IntegrationAuthorizationError):
            await work.execute(first["run_id"])
        await work.failure(first["run_id"])
        assert (await f.db.get_run(UUID(first["run_id"]))).status.value == "failed"
        assert queued(await f.client.get(f.base + "/queue")) == ["p1", "p2"]
        # Reconnected: the next slot tries again under a new attempt of the same approval.
        posting.connected = True
        second = await f.common.dispatch_scheduled_workflow(occurrence(f.configured, "slot-2"))
        assert second["run_id"] != first["run_id"]
        await work.execute(second["run_id"])
        assert queued(await f.client.get(f.base + "/queue")) == ["p2"]
    assert len(posting.zernio.posts) == 1
    assert await runs(f) == 2


@pytest.mark.asyncio
async def test_a_member_who_left_takes_their_queued_post_with_them(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch())
    async with f.client:
        assert (await queue(f, "p1")).status_code == 200
        approval = await f.db.pool.fetchval(
            "SELECT approval_id FROM linkedin_queue WHERE project_id=$1", f.project.id
        )
        await f.db.pool.execute(
            "UPDATE effect_receipts SET result = jsonb_set(result, '{actor}', '\"user_gone\"') "
            "WHERE execution_key = $1",
            f"linkedin:approved:{approval}",
        )
        assert await f.common.dispatch_scheduled_workflow(occurrence(f.configured)) == {}
    assert (
        await f.db.pool.fetchval(
            "SELECT count(*) FROM linkedin_queue WHERE project_id=$1", f.project.id
        )
        == 0
    )
    assert len(await events(f, "linkedin_queue_left")) == 1
    assert await runs(f) == 0


@pytest.mark.asyncio
async def test_slots_never_start_by_hand(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    workflow = await f.db.get_workflow(linkedin_slots.WORKFLOW_ID)
    with pytest.raises(WorkflowInputError, match="publish it"):
        await start_workflow_run(
            runtime=f.runtime,
            settings=f.settings,
            workflow=workflow,
            project_id=f.project.id,
            started_by_clerk_user_id=ACTOR,
            input_payload={},
            project_workflow_id=f.configured.id,
        )
    await f.client.aclose()


@pytest.mark.asyncio
async def test_the_calendar_names_each_slots_post_in_order(publication_db, monkeypatch):
    from tin_lite.system_week import upcoming_occurrences, week_window

    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC) + timedelta(days=1))
    put(f, posts_of(12))
    today = datetime.now(UTC).date()
    monday = today + timedelta(days=7 - today.weekday())
    week = {"start": monday.isoformat(), "timezone": "Europe/Istanbul"}

    async def details():
        answer = await f.client.get(f"/api/projects/{f.project.id}/week", params=week)
        assert answer.status_code == 200, answer.text
        return [
            item["detail"]
            for item in answer.json()["occurrences"]
            if item["workflow_key"] == linkedin_slots.KEY
        ]

    async with f.client:
        assert await details() == ["Nothing queued, so it passes"] * 5
        assert (await queue(f, *[f"p{n}" for n in range(1, 13)])).status_code == 200
        # The slots before next week's take the first posts.
        begin, _ = week_window(monday, "Europe/Istanbul")
        configured = await f.db.get_project_workflow(f.configured.id)
        now = datetime.now(UTC)
        before = sum(
            item.state == "planned"
            for item in upcoming_occurrences([configured], start=now, end=begin, now=now)
        )
        first = await details()
        assert first == [f"Posts: Post {before + n} of 12" for n in range(1, 6)]


@pytest.mark.asyncio
async def test_a_batch_of_nine_saves_and_its_ninth_post_can_be_queued(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC) + timedelta(days=1))
    put(f, posts_of(9))
    async with f.client:
        answer = await queue(f, "p9")
        assert answer.status_code == 200, answer.text
        # The queue takes p1 to p12 (migration 103), not only Tin's batch of six.
        assert queued(answer) == ["p9"]
