"""LinkedIn posting slots: posts approved from their exact previews wait in order, each slot
posts the oldest as the member who approved it (or passes without a run when nothing approved is
left), and the first comment goes with it. Every approved post gets posted or is shown to the
founder; nothing posts without an approval of exactly that post."""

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
    MEMBER,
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


def batch(*, first_comment=COMMENT, text="Exact approved text", target=PAGE["urn"], third=None):
    value = draft(text=text, target=target)
    post = {**value["posts"][0], "first_comment": first_comment}
    second = {**post, "id": "p2", "text": "The second post", "first_comment": ""}
    extra = [{**second, "id": "p3", "text": third}] if third else []
    return {**value, "posts": [post, second, *extra]}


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


async def pick(f, post_id="p1"):
    preview = await f.client.post(
        f.base + "/preview", json={"path": DRAFT_PATH, "post_id": post_id}
    )
    assert preview.status_code == 200, preview.text
    return await f.client.post(
        f.base + "/up-next",
        json={"preview_token": preview.json()["preview_token"], "request_id": str(uuid4())},
    )


async def preview(f, post_id):
    shown = await f.client.post(f.base + "/preview", json={"path": DRAFT_PATH, "post_id": post_id})
    assert shown.status_code == 200, shown.text
    return shown.json()["preview_token"]


def queued(response):
    return [item["post_id"] for item in response.json()["queue"]]


async def published_posts(f):
    return [post["text"] for post in f.runtime.integrations.linkedin_posting.zernio.posts]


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
async def test_approved_posts_join_the_queue_in_order_and_none_replaces_another(
    publication_db, monkeypatch
):
    f = await fixture(publication_db, monkeypatch)
    put(f, batch(third="The third post"))
    async with f.client:
        early = await pick(f)
        assert early.status_code == 409 and "posting slots" in early.json()["detail"]
        f.configured = await save_slots(f, datetime.now(UTC) + timedelta(days=2))
        first = await pick(f)
        assert first.status_code == 200, first.text
        assert first.json()["up_next"]["post_id"] == "p1"
        # "Pick a post" opens the newest batch.
        assert first.json()["batch"] == DRAFT_PATH
        assert first.json()["up_next"]["title"] == "Exact approved text"
        assert first.json()["slots"]["schedule"]["weekdays"] == ["monday", "wednesday", "friday"]
        # Approving another post adds it behind the first; it never replaces it.
        assert queued(await pick(f, "p3")) == ["p1", "p3"]
        second = await pick(f, "p2")
        assert queued(second) == ["p1", "p3", "p2"]
        assert second.json()["up_next"]["post_id"] == "p1"
        # Each post knows its slot: the next one, then the ones after it, in order.
        slot_at = [item["slot_at"] for item in second.json()["queue"]]
        assert slot_at == sorted(slot_at) and len(set(slot_at)) == 3
        assert second.json()["slots"]["next_free_at"] > slot_at[-1]
        # Approving the same post again keeps its place.
        assert queued(await pick(f, "p1")) == ["p1", "p3", "p2"]
        # The reader shows the queue from any batch.
        read = await f.client.get(f.base + "/drafts", params={"path": DRAFT_PATH})
        assert [item["post_id"] for item in read.json()["queue"]] == ["p1", "p3", "p2"]
        # Taking one named post out leaves the others in place.
        cleared = await f.client.delete(
            f.base + "/up-next", params={"path": DRAFT_PATH, "post_id": "p3"}
        )
        assert queued(cleared) == ["p1", "p2"]
        # Slots post as a page, never a member's own profile.
        put(f, batch(target=MEMBER["urn"]))
        personal = await pick(f)
        assert personal.status_code == 409 and "as a page" in personal.json()["detail"]
    assert await runs(f) == 0


@pytest.mark.asyncio
async def test_a_slot_with_nothing_up_next_passes_without_a_run(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    async with f.client:
        assert await f.common.dispatch_scheduled_workflow(occurrence(f.configured)) == {}
    assert await runs(f) == 0
    saved = await f.db.get_project_workflow(f.configured.id)
    assert saved.status == "active" and saved.next_run_at > datetime.now(UTC)


@pytest.mark.asyncio
async def test_a_slot_posts_the_post_up_next_as_the_member_who_picked_it(
    publication_db, monkeypatch
):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch())
    async with f.client:
        assert (await pick(f)).status_code == 200
        dispatched = await f.common.dispatch_scheduled_workflow(occurrence(f.configured))
        # A retried activity finds the run it started.
        again = await f.common.dispatch_scheduled_workflow(occurrence(f.configured))
        assert again == dispatched
        run = await f.db.get_run(UUID(dispatched["run_id"]))
        assert dispatched["executor"] == "social.linkedin_publish"
        assert run.started_by_clerk_user_id == ACTOR and run.trigger_source == "schedule"
        assert run.project_workflow_id is None
        posting = f.runtime.integrations.linkedin_posting
        await activities(f.db, f.storage, posting).execute(dispatched["run_id"])
        assert posting.zernio.posts[0]["first_comment"] == COMMENT
        # Once out, it leaves the queue, and with nothing else approved the next slot passes.
        state = await f.client.get(f.base + "/up-next")
        assert state.json()["up_next"] is None
        assert await f.common.dispatch_scheduled_workflow(occurrence(f.configured, "slot-2")) == {}
    assert await runs(f) == 1


@pytest.mark.asyncio
async def test_a_post_changed_after_its_pick_leaves_up_next(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch())
    async with f.client:
        assert (await pick(f)).status_code == 200

        # Saved in the reader: it leaves up next as soon as the edit is saved.
        async def commit(*, changes, **_):
            f.storage.repo.edit({item["path"]: item["content"].encode() for item in changes})
            return SimpleNamespace(revision=f.storage.repo.head)

        f.runtime.project_files = SimpleNamespace(commit=commit)
        read = await f.client.get(f.base + "/drafts", params={"path": DRAFT_PATH})
        edited = batch(text="Edited after the pick")
        saved = await f.client.put(
            f.base + "/drafts",
            json={
                "path": DRAFT_PATH,
                "expected_revision": read.json()["revision"],
                "request_id": str(uuid4()),
                "draft": edited,
            },
        )
        assert saved.status_code == 200, saved.text
        assert (await f.client.get(f.base + "/up-next")).json()["up_next"] is None
        assert len(await events(f, "linkedin_up_next_changed")) == 1
        # Changed some other way (an agent's commit): the slot checks the exact post, takes it
        # out and, with nothing else approved, passes.
        assert (await pick(f)).status_code == 200
        put(f, batch(text="Changed by a commit"))
        assert await f.common.dispatch_scheduled_workflow(occurrence(f.configured)) == {}
        assert (await f.client.get(f.base + "/up-next")).json()["up_next"] is None
    assert await runs(f) == 0
    assert len(await events(f, "linkedin_up_next_changed")) == 2


@pytest.mark.asyncio
async def test_a_failed_slot_keeps_the_post_up_next_for_the_next_slot(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch())
    posting = f.runtime.integrations.linkedin_posting
    async with f.client:
        assert (await pick(f)).status_code == 200
        posting.connected = False
        first = await f.common.dispatch_scheduled_workflow(occurrence(f.configured))
        work = activities(f.db, f.storage, posting)
        with pytest.raises(IntegrationAuthorizationError):
            await work.execute(first["run_id"])
        await work.failure(first["run_id"])
        assert (await f.db.get_run(UUID(first["run_id"]))).status.value == "failed"
        assert (await f.client.get(f.base + "/up-next")).json()["up_next"]["post_id"] == "p1"
        # Reconnected: the next slot tries again under a new attempt of the same approval.
        posting.connected = True
        second = await f.common.dispatch_scheduled_workflow(occurrence(f.configured, "slot-2"))
        assert second["run_id"] != first["run_id"]
        await work.execute(second["run_id"])
    assert len(posting.zernio.posts) == 1
    assert await runs(f) == 2


@pytest.mark.asyncio
async def test_decisions_ask_for_a_pick_the_day_before_an_empty_slot(publication_db, monkeypatch):
    soon = datetime.now(UTC) + timedelta(hours=3)
    f = await fixture(publication_db, monkeypatch, slots_at=soon)
    put(f, batch())
    async with f.client:
        state = await f.client.get(f.base + "/up-next")
        notice = state.json()["notice"]
        assert notice["ready"] == 2 and notice["waiting_for_cards"] == 0
        assert notice["path"] == DRAFT_PATH and notice["timezone"] == "Europe/Istanbul"
        listed = structured(
            await f.server.call_tool("list_open_decisions", {"project_id": str(f.project.id)})
        )
        assert listed["linkedin_slot"]["ready"] == 2
        assert (await pick(f)).status_code == 200
        assert (await f.client.get(f.base + "/up-next")).json()["notice"] is None
        await f.client.delete(f.base + "/up-next")
        assert (await f.client.get(f.base + "/up-next")).json()["notice"]["ready"] == 2
        await f.db.pool.execute(
            "UPDATE project_workflows SET next_run_at=$2 WHERE id=$1",
            f.configured.id,
            datetime.now(UTC) + timedelta(days=3),
        )
        assert (await f.client.get(f.base + "/up-next")).json()["notice"] is None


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
async def test_the_calendar_names_the_post_the_next_slot_posts(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC) + timedelta(days=1))
    put(f, batch())
    today = datetime.now(UTC).date()
    monday = today + timedelta(days=7 - today.weekday())
    week = {"start": monday.isoformat(), "timezone": "Europe/Istanbul"}
    async with f.client:
        empty = await f.client.get(f"/api/projects/{f.project.id}/week", params=week)
        assert empty.status_code == 200, empty.text
        slots = [
            item
            for item in empty.json()["occurrences"]
            if item["workflow_key"] == linkedin_slots.KEY
        ]
        # Each slot names the approved post it posts, in order; the rest say nothing is yet.
        empty_line = "Nothing approved for it yet, so it passes"
        assert [item["detail"] for item in slots] == [empty_line] * 3
        assert (await pick(f)).status_code == 200
        assert (await pick(f, "p2")).status_code == 200
        picked = await f.client.get(f"/api/projects/{f.project.id}/week", params=week)
        slots = [
            item
            for item in picked.json()["occurrences"]
            if item["workflow_key"] == linkedin_slots.KEY
        ]
        assert [item["detail"] for item in slots] == [
            "Posts: Exact approved text",
            "Posts: The second post",
            empty_line,
        ]


@pytest.mark.asyncio
async def test_a_batch_of_nine_saves_and_its_ninth_post_can_be_up_next(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC) + timedelta(days=1))
    value = batch()
    first = value["posts"][0]
    posts = [
        {**first, "id": f"p{n}", "text": f"Post {n} of nine", "first_comment": ""}
        for n in range(1, 10)
    ]
    put(f, {**value, "posts": posts})
    async with f.client:
        picked = await pick(f, "p9")
        assert picked.status_code == 200, picked.text
        # The queue takes p1 to p12 (migrations 083 and 099), not only Tin's batch of six.
        assert picked.json()["up_next"]["post_id"] == "p9"


@pytest.mark.asyncio
async def test_each_slot_posts_the_oldest_approved_post(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch(third="The third post"))
    posting = f.runtime.integrations.linkedin_posting
    work = activities(f.db, f.storage, posting)
    async with f.client:
        for post_id in ("p2", "p3", "p1"):
            assert (await pick(f, post_id)).status_code == 200
        for name in ("slot-1", "slot-2", "slot-3"):
            dispatched = await f.common.dispatch_scheduled_workflow(occurrence(f.configured, name))
            await work.execute(dispatched["run_id"])
        assert await published_posts(f) == [
            "The second post",
            "The third post",
            "Exact approved text",
        ]
        assert queued(await f.client.get(f.base + "/up-next")) == []
        assert await f.common.dispatch_scheduled_workflow(occurrence(f.configured, "slot-4")) == {}
    assert await runs(f) == 3


@pytest.mark.asyncio
async def test_a_changed_post_is_skipped_and_the_next_posts_in_the_same_slot(
    publication_db, monkeypatch
):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch())
    posting = f.runtime.integrations.linkedin_posting
    async with f.client:
        assert queued(await pick(f, "p1")) == ["p1"]
        assert queued(await pick(f, "p2")) == ["p1", "p2"]
        # An agent's commit changes the first approved post after its approval.
        value = batch()
        value["posts"][0]["text"] = "Changed by a commit"
        put(f, value)
        dispatched = await f.common.dispatch_scheduled_workflow(occurrence(f.configured))
        assert dispatched["executor"] == "social.linkedin_publish"
        await activities(f.db, f.storage, posting).execute(dispatched["run_id"])
        # The changed version never posts; the next approved post went out in its place.
        assert await published_posts(f) == ["The second post"]
        assert queued(await f.client.get(f.base + "/up-next")) == []
    assert len(await events(f, "linkedin_up_next_changed")) == 1
    assert await runs(f) == 1


@pytest.mark.asyncio
async def test_publishing_by_hand_takes_the_post_out_of_the_queue(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch())
    posting = f.runtime.integrations.linkedin_posting
    async with f.client:
        assert queued(await pick(f, "p1")) == ["p1"]
        assert queued(await pick(f, "p2")) == ["p1", "p2"]
        token = await preview(f, "p2")
        published = await f.client.post(
            f.base + "/publish", json={"preview_token": token, "request_id": str(uuid4())}
        )
        assert published.status_code == 200, published.text
        await activities(f.db, f.storage, posting).execute(published.json()["run_id"])
        # Only the post that went out leaves; the first keeps its place.
        assert queued(await f.client.get(f.base + "/up-next")) == ["p1"]
    assert await published_posts(f) == ["The second post"]


@pytest.mark.asyncio
async def test_a_ready_post_nobody_approved_never_posts(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch())
    async with f.client:
        # Both posts are "ready", and one was even previewed, but nobody approved either.
        await preview(f, "p1")
        assert await f.common.dispatch_scheduled_workflow(occurrence(f.configured)) == {}
    assert await runs(f) == 0
    assert await published_posts(f) == []


@pytest.mark.asyncio
async def test_approving_several_posts_at_once_keeps_their_order(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC) + timedelta(days=1))
    put(f, batch(third="The third post"))
    async with f.client:
        assert queued(await pick(f, "p2")) == ["p2"]
        tokens = [await preview(f, "p3"), await preview(f, "p1")]
        request = str(uuid4())
        arguments = {
            "project_id": str(f.project.id),
            "preview_tokens": tokens,
            "request_id": request,
        }
        approved = structured(await f.server.call_tool("approve_linkedin_posts", arguments))
        assert [item["post_id"] for item in approved["queue"]] == ["p2", "p3", "p1"]
        # Retrying the same call approves nothing twice and keeps the order.
        again = structured(await f.server.call_tool("approve_linkedin_posts", arguments))
        assert [item["post_id"] for item in again["queue"]] == ["p2", "p3", "p1"]
        # A token from nowhere approves nothing, not even the valid posts before it.
        put(f, batch(third="The third post"))
        await f.client.delete(f.base + "/up-next", params={"path": DRAFT_PATH, "post_id": "p1"})
        with pytest.raises(Exception, match="Post 2"):
            await f.server.call_tool(
                "approve_linkedin_posts",
                {
                    "project_id": str(f.project.id),
                    "preview_tokens": [await preview(f, "p1"), str(uuid4())],
                    "request_id": str(uuid4()),
                },
            )
        assert queued(await f.client.get(f.base + "/up-next")) == ["p2", "p3"]
    assert await runs(f) == 0


class SlackSpy:
    def __init__(self):
        self.posts = []

    async def post(self, project_id, *, channel_id, text, blocks):
        self.posts.append((project_id, channel_id, text))
        return "1700000000.000100"


@pytest.mark.asyncio
async def test_an_empty_queue_nudges_once_in_activity_and_slack(publication_db, monkeypatch):
    soon = datetime.now(UTC) + timedelta(hours=3)
    f = await fixture(publication_db, monkeypatch, slots_at=soon)
    put(f, batch())
    slack = SlackSpy()
    f.runtime.integrations.slack = slack
    await f.db.pool.execute(
        "UPDATE project_workflows SET summary_destinations=$2::jsonb WHERE id=$1",
        f.configured.id,
        json.dumps(
            [{"provider_key": "messaging.slack", "channel_id": "C0123456", "channel_name": "li"}]
        ),
    )
    nudge = linkedin_slots.nudge_empty_slots
    assert await nudge(f.runtime, f.settings) == 1
    # Later passes, or another process, see the same slot and stay quiet.
    assert await nudge(f.runtime, f.settings) == 0
    assert await nudge(f.runtime, f.settings, now=datetime.now(UTC) + timedelta(hours=1)) == 0
    [line] = await events(f, "linkedin_slot_empty")
    assert "Nothing is approved for the LinkedIn post" in line["summary"]
    assert "2 posts are ready to approve" in line["summary"]
    [(poster, channel, text)] = slack.posts
    assert poster == f.project.id and channel == "C0123456"
    assert f"/decisions?project={f.project.id}" in text
    async with f.client:
        # With a post approved, the next slot has something to post: no nudge.
        await f.db.pool.execute(
            "UPDATE project_workflows SET next_run_at=$2 WHERE id=$1",
            f.configured.id,
            soon + timedelta(hours=1),
        )
        assert (await pick(f)).status_code == 200
    assert await nudge(f.runtime, f.settings) == 0
    assert len(slack.posts) == 1


@pytest.mark.asyncio
async def test_an_empty_slot_without_a_slack_channel_still_nudges_in_activity(
    publication_db, monkeypatch
):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC) + timedelta(hours=3))
    slack = SlackSpy()
    f.runtime.integrations.slack = slack
    assert await linkedin_slots.nudge_empty_slots(f.runtime, f.settings) == 1
    assert len(await events(f, "linkedin_slot_empty")) == 1
    assert slack.posts == []
    await f.client.aclose()


def _backfill_sql() -> str:
    """The migration's one-time search for approvals that never reached a slot."""

    from pathlib import Path

    text = (
        Path(__file__).parents[1] / "migrations" / "099_linkedin_approved_queue.sql"
    ).read_text()
    return text[text.index("INSERT INTO linkedin_unqueued_approvals") :]


@pytest.mark.asyncio
async def test_an_orphaned_approval_asks_the_founder_and_never_posts_by_itself(
    publication_db, monkeypatch
):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch())
    posts = LinkedInPosts(f.runtime, f.settings)
    async with f.client:
        # The old one-post table: p1 was approved, then p2 replaced it before any slot.
        first = await posts.preview(f.project.id, ACTOR, path=DRAFT_PATH, post_id="p1")
        await posts.approve(
            f.project.id, ACTOR, preview_token=first["preview_token"], request_id=uuid4()
        )
        assert queued(await pick(f, "p2")) == ["p2"]
        await f.db.pool.execute(_backfill_sql())
        state = (await f.client.get(f.base + "/up-next")).json()
        [orphan] = state["unqueued"]
        assert orphan["post_id"] == "p1" and orphan["title"] == "Exact approved text"
        assert orphan["reason"] == "replaced" and orphan["approved_by_you"]
        listed = structured(
            await f.server.call_tool("list_open_decisions", {"project_id": str(f.project.id)})
        )
        assert [item["post_id"] for item in listed["linkedin_unqueued"]] == ["p1"]
        # The slot posts only the queued post, never the orphaned approval.
        dispatched = await f.common.dispatch_scheduled_workflow(occurrence(f.configured))
        posting = f.runtime.integrations.linkedin_posting
        await activities(f.db, f.storage, posting).execute(dispatched["run_id"])
        assert await f.common.dispatch_scheduled_workflow(occurrence(f.configured, "s2")) == {}
        assert await published_posts(f) == ["The second post"]
        # Approving it again puts it in the queue and settles the Decision.
        assert queued(await pick(f, "p1")) == ["p1"]
        assert (await f.client.get(f.base + "/up-next")).json()["unqueued"] == []
        # The backfill finds nothing more: p1 is queued, p2 went out.
        await f.db.pool.execute(_backfill_sql())
        assert (await f.client.get(f.base + "/up-next")).json()["unqueued"] == []


@pytest.mark.asyncio
async def test_an_approval_whose_post_changed_since_is_not_asked_about(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch())
    posts = LinkedInPosts(f.runtime, f.settings)
    async with f.client:
        first = await posts.preview(f.project.id, ACTOR, path=DRAFT_PATH, post_id="p1")
        await posts.approve(
            f.project.id, ACTOR, preview_token=first["preview_token"], request_id=uuid4()
        )
        await f.db.pool.execute(_backfill_sql())
        assert len((await f.client.get(f.base + "/up-next")).json()["unqueued"]) == 1
        put(f, batch(text="Rewritten since"))
        assert (await f.client.get(f.base + "/up-next")).json()["unqueued"] == []
        # Letting it go removes it for good.
        put(f, batch())
        await f.client.delete(f.base + "/up-next", params={"path": DRAFT_PATH, "post_id": "p1"})
        assert (await f.client.get(f.base + "/up-next")).json()["unqueued"] == []


@pytest.mark.asyncio
async def test_a_post_whose_approver_left_waits_in_decisions_and_the_next_posts(
    publication_db, monkeypatch
):
    f = await fixture(publication_db, monkeypatch, slots_at=datetime.now(UTC))
    put(f, batch())
    async with f.client:
        assert queued(await pick(f, "p1")) == ["p1"]
        assert queued(await pick(f, "p2")) == ["p1", "p2"]
        # The member who approved p1 is no longer in the project.
        approval_id = await f.db.pool.fetchval(
            "SELECT approval_id FROM linkedin_up_next WHERE post_id='p1'"
        )
        await f.db.pool.execute(
            'UPDATE effect_receipts SET result = result || \'{"actor": "gone"}\'::jsonb '
            "WHERE execution_key = 'linkedin:approved:' || $1::text",
            str(approval_id),
        )
        real = f.db.has_project_access

        async def access(*, project_id, clerk_user_id, **kwargs):
            if clerk_user_id == "gone":
                return False
            return await real(project_id=project_id, clerk_user_id=clerk_user_id, **kwargs)

        monkeypatch.setattr(f.db, "has_project_access", access)
        dispatched = await f.common.dispatch_scheduled_workflow(occurrence(f.configured))
        posting = f.runtime.integrations.linkedin_posting
        await activities(f.db, f.storage, posting).execute(dispatched["run_id"])
        assert await published_posts(f) == ["The second post"]
        [orphan] = (await f.client.get(f.base + "/up-next")).json()["unqueued"]
        assert orphan["post_id"] == "p1" and orphan["reason"] == "approver_left"
