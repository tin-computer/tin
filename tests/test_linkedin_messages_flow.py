"""LinkedIn messages end to end: a run names people and one message, and its activities send
it to each from a synthetic LinkedIn sandbox, one at a time, in the account's hours."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from temporalio.exceptions import ApplicationError
from test_connection_collection import USER
from test_connection_collection import collection_db as collection_db
from test_linkedin_engagers import fixture
from test_linkedin_requests_flow import Clock

from tin_lite import linkedin_messages_activities
from tin_lite import linkedin_messages_store as store
from tin_lite import linkedin_requests as requests
from tin_lite.connection_collection import CollectionError
from tin_lite.linkedin_messages_activities import LinkedInMessagesActivities
from tin_lite.procedure_control import stop_procedure
from tin_lite.workflow_inputs import WorkflowInputError

# Monday 14 December 2026, 10:00 in San Francisco.
MONDAY = datetime(2026, 12, 14, 18, tzinfo=UTC)
MESSAGE = "hey {first_name}. I'm also in SF and would love to grab a coffee."
THREAD = "urn:li:messagingThread:2-ZTk0YTM2ZjQtNDhlYS00ZGE3"


def target(n: int) -> str:
    return f"ACoAAB{n:020d}"


class MessageCloud:
    """The LinkedIn sandbox for messages: answers each person as told."""

    def __init__(self, db, outcomes=None):
        self.db, self.outcomes = db, outcomes or {}
        self.calls, self.cleaned = [], []

    async def engagement(self, conn, *, execution_key, run_id, session, packet, seconds=270):
        assert session["cookies"] and packet["actor"]["key"]
        assert packet["kind"] == "linkedin_message"
        self.calls.append(packet)
        await self.db.save_effect_progress(
            conn, execution_key=execution_key, result={"sandbox_id": f"sandbox-{len(self.calls)}"}
        )
        profile = packet["profile"]
        answer = self.outcomes.get(profile, "sent")
        if isinstance(answer, Exception):
            raise answer
        n = len(self.calls)
        return {
            "profile": profile,
            "outcome": answer,
            "member": target(n),
            "first_name": f"Person{n}",
            "thread": THREAD if answer == "sent" else None,
            "message": None,
        }

    async def cleanup(self, sandbox_id):
        self.cleaned.append(sandbox_id)


async def messages_run(f, people, message=MESSAGE, *, by=USER, **extra) -> str:
    db = f.db
    workflow_id = await db.pool.fetchval("SELECT id FROM workflows WHERE key=$1", store.KEY)
    if workflow_id is None:
        workflow_id = uuid4()
        await db.pool.execute(
            """INSERT INTO workflows (id,key,title,executor,definition_repo_id,
                    definition_path,current_commit_sha,version_label,definition)
               VALUES ($1,$2,$2,$2,'registry/workflows','r.json',$3,'1','{}')""",
            workflow_id,
            store.KEY,
            "e" * 40,
        )
    run_id = uuid4()
    inputs = {
        "project_id": str(f.project.id),
        "people": people,
        "message": message,
        "timezone": "America/Los_Angeles",
        **extra,
    }
    await db.pool.execute(
        """INSERT INTO workflow_runs
           (id,project_id,workflow_id,executor,definition_commit_sha,temporal_workflow_id,
            thread_id,generation,fencing_token,status,lease_active,started_by_clerk_user_id,input)
           VALUES ($1,$2,$3,$4,$5,$6,$7,1,1,'pending',false,$8,$9::jsonb)""",
        run_id,
        f.project.id,
        workflow_id,
        store.KEY,
        "e" * 40,
        f"{store.KEY}:{run_id}",
        str(run_id),
        by,
        json.dumps(inputs),
    )
    return str(run_id)


def sender(f, cloud):
    return LinkedInMessagesActivities(
        database=f.db, storage=f.storage, settings=f.store.settings, cipher=f.cipher, cloud=cloud
    )


async def rows(f, run_id):
    return await f.db.pool.fetch(
        "SELECT * FROM linkedin_messages WHERE run_id = $1 ORDER BY position", UUID(run_id)
    )


async def drive(acts, run_id, clock, *, steps=40):
    """Follow the workflow's steps as Temporal would, moving the clock over each wait."""

    for _ in range(steps):
        step = await acts.next(run_id)
        if step["action"] == "done":
            return
        if step["action"] == "wait":
            clock.now += timedelta(seconds=step["seconds"])
            continue
        sent = await acts.send({"run_id": run_id, "message_id": step["message_id"]})
        if sent.get("outcome") == "wait":
            clock.now += timedelta(seconds=sent.get("wait") or 60)
    raise AssertionError("the run never finished")


@pytest.fixture
def clock(monkeypatch):
    clock = Clock(MONDAY)
    monkeypatch.setattr(linkedin_messages_activities, "datetime", clock())
    return clock


async def test_each_connection_named_gets_the_message_once_in_san_francisco_hours(
    collection_db, clock
):
    f = await fixture(collection_db)
    cloud = MessageCloud(f.db, outcomes={"not-a-connection": "not_connected"})
    acts = sender(f, cloud)
    people = [
        "https://www.linkedin.com/in/raghav-arora/",
        "linkedin.com/in/not-a-connection",
        "https://www.linkedin.com/in/raghav-arora",
        "https://www.linkedin.com/in/jp-mohler/",
    ]
    run_id = await messages_run(f, people)
    assert await acts.prepare(run_id) == {"queued": 3, "repeat": 0}
    # Preparing again lines up nobody twice.
    assert await acts.prepare(run_id) == {"queued": 3, "repeat": 0}
    await drive(acts, run_id, clock)
    found = await rows(f, run_id)
    assert [(r["profile"], r["status"]) for r in found] == [
        ("raghav-arora", "sent"),
        ("not-a-connection", "not_connected"),
        ("jp-mohler", "sent"),
    ]
    assert found[0]["thread"] == THREAD and found[0]["first_name"] == "Person1"
    # The sandbox got the words and a token of the message's own, never resent.
    assert [c["profile"] for c in cloud.calls] == ["raghav-arora", "not-a-connection", "jp-mohler"]
    assert {c["message"] for c in cloud.calls} == {MESSAGE}
    assert cloud.calls[0]["origin_token"] == store.origin_token(found[0]["id"])
    # A few minutes apart, on a weekday inside 09:00–17:00 in San Francisco.
    sent = [r["attempted_at"] for r in found]
    for earlier, later in zip(sent, sent[1:], strict=False):
        assert later - earlier >= store.GAP
    assert all(9 <= (moment - timedelta(hours=8)).hour < 17 for moment in sent)
    await acts.finish(run_id)
    run = await f.db.get_run(UUID(run_id))
    assert run.status.value == "succeeded"
    assert run.artifact_path == f"people/linkedin-messages/{run_id}.md"


async def test_a_message_that_may_have_gone_out_is_never_sent_again(collection_db, clock):
    f = await fixture(collection_db)
    cloud = MessageCloud(f.db, outcomes={"someone": CollectionError("cloud_failed")})
    acts = sender(f, cloud)
    run_id = await messages_run(f, ["linkedin.com/in/someone"])
    await acts.prepare(run_id)
    await drive(acts, run_id, clock)
    assert [r["status"] for r in await rows(f, run_id)] == ["uncertain"]
    assert len(cloud.calls) == 1
    # A retried send of the same message reads its receipt and goes nowhere.
    row = (await rows(f, run_id))[0]
    again = await acts.send({"run_id": run_id, "message_id": str(row["id"])})
    assert again["outcome"] == "skip" and again["status"] == "uncertain"
    assert len(cloud.calls) == 1
    assert [r["status"] for r in await rows(f, run_id)] == ["uncertain"]


async def test_nobody_gets_the_same_words_twice_from_the_same_account(collection_db, clock):
    f = await fixture(collection_db)
    cloud = MessageCloud(f.db)
    acts = sender(f, cloud)
    first = await messages_run(f, ["linkedin.com/in/raghav-arora"])
    await acts.prepare(first)
    await drive(acts, first, clock)
    again = await messages_run(
        f, ["https://www.linkedin.com/in/Raghav-Arora/", "linkedin.com/in/b"]
    )
    assert await acts.prepare(again) == {"queued": 1, "repeat": 1}
    # Other words are another message.
    other = await messages_run(f, ["linkedin.com/in/raghav-arora"], "Thanks for the coffee!")
    assert await acts.prepare(other) == {"queued": 1, "repeat": 0}


async def test_a_message_waits_for_the_window_and_the_owner_s_switch(collection_db, clock):
    f = await fixture(collection_db)
    acts = sender(f, MessageCloud(f.db))
    # Saturday: the first message waits for Monday 09:00 in San Francisco.
    clock.now = datetime(2026, 12, 19, 18, tzinfo=UTC)
    run_id = await messages_run(f, ["linkedin.com/in/someone"])
    await acts.prepare(run_id)
    step = await acts.next(run_id)
    assert step["action"] == "wait"
    # Turned off on the LinkedIn card: a run refuses to start.
    async with f.db.pool.acquire() as conn:
        await requests.set_sending(conn, f.project.id, USER, enabled=False)
    with pytest.raises(WorkflowInputError, match="Sending is turned off"):
        await acts.prepare(await messages_run(f, ["linkedin.com/in/other"]))


async def test_linkedin_s_warning_pauses_the_account_and_sends_nothing(collection_db, clock):
    f = await fixture(collection_db)
    cloud = MessageCloud(f.db, outcomes={"a": CollectionError("challenge")})
    acts = sender(f, cloud)
    run_id = await messages_run(f, ["linkedin.com/in/a", "linkedin.com/in/b"])
    await acts.prepare(run_id)
    step = await acts.next(run_id)
    assert (await acts.send({"run_id": run_id, "message_id": step["message_id"]}))[
        "outcome"
    ] == "paused"
    assert [r["status"] for r in await rows(f, run_id)] == ["queued", "queued"]
    async with f.db.pool.acquire() as conn:
        assert (await requests.sending(conn, f.project.id, USER))["held"] is True
    assert (await acts.next(run_id)) == {"action": "wait", "seconds": 6 * 3600}


async def test_a_name_that_isn_t_a_profile_stops_the_run_before_anything_goes(collection_db, clock):
    f = await fixture(collection_db)
    cloud = MessageCloud(f.db)
    acts = sender(f, cloud)
    run_id = await messages_run(f, ["linkedin.com/in/a", "Raghav Arora"])
    with pytest.raises(WorkflowInputError, match="Raghav Arora"):
        await acts.prepare(run_id)
    bad_zone = await messages_run(f, ["linkedin.com/in/a"], timezone="San Francisco")
    with pytest.raises(WorkflowInputError, match="time zone"):
        await acts.prepare(bad_zone)
    assert await rows(f, run_id) == [] and cloud.calls == []


async def test_a_failed_run_sends_nothing_still_waiting(collection_db, clock):
    f = await fixture(collection_db)
    acts = sender(f, MessageCloud(f.db))
    run_id = await messages_run(f, ["linkedin.com/in/a", "linkedin.com/in/b"])
    await acts.prepare(run_id)
    await acts.failure({"run_id": run_id, "error": "boom"})
    assert [r["status"] for r in await rows(f, run_id)] == ["lapsed", "lapsed"]


async def test_a_turn_that_never_reached_linkedin_goes_again(collection_db, clock):
    f = await fixture(collection_db)

    class NoSandbox(MessageCloud):
        """The first turn fails before any sandbox starts."""

        async def engagement(self, conn, **kwargs):
            if not self.calls:
                self.calls.append(kwargs["packet"])
                raise CollectionError("cloud_unavailable")
            return await super().engagement(conn, **kwargs)

    cloud = NoSandbox(f.db)
    acts = sender(f, cloud)
    run_id = await messages_run(f, ["linkedin.com/in/someone"])
    await acts.prepare(run_id)
    await drive(acts, run_id, clock)
    found = await rows(f, run_id)
    assert [(r["status"], r["tries"]) for r in found] == [("sent", 2)]
    assert len(cloud.calls) == 2


async def test_linkedin_s_weekly_limit_on_requests_doesn_t_hold_messages(collection_db, clock):
    f = await fixture(collection_db)
    cloud = MessageCloud(f.db)
    acts = sender(f, cloud)
    start = clock.now
    run_id = await messages_run(f, ["linkedin.com/in/someone"])
    await acts.prepare(run_id)
    # LinkedIn said enough connection requests for this week: requests wait for next week.
    # `sending` reads the real clock, so the pause runs a week from now, not from the
    # frozen MONDAY (from which it would have ended on 2026-12-21).
    async with f.db.pool.acquire() as conn:
        week = max(clock.now, datetime.now(UTC)) + timedelta(days=7)
        await requests.pause(conn, USER, "limit", until=week)
        assert (await requests.sending(conn, f.project.id, USER))["paused"] is True
    await drive(acts, run_id, clock)
    found = await rows(f, run_id)
    assert [r["status"] for r in found] == ["sent"]
    # Sent the same day, not a week later.
    assert found[0]["attempted_at"] - start < timedelta(hours=12)


async def test_stopping_a_run_sends_nothing_still_waiting(collection_db, clock):
    f = await fixture(collection_db)
    cloud = MessageCloud(f.db)
    acts = sender(f, cloud)
    run_id = await messages_run(f, ["linkedin.com/in/a", "linkedin.com/in/b", "linkedin.com/in/c"])
    await acts.prepare(run_id)
    step = await acts.next(run_id)
    assert (await acts.send({"run_id": run_id, "message_id": step["message_id"]}))[
        "outcome"
    ] == "sent"
    handle = SimpleNamespace(cancel=AsyncMock())
    runtime = SimpleNamespace(
        database=f.db, temporal=SimpleNamespace(get_workflow_handle=Mock(return_value=handle))
    )
    # Only a member of the project can stop it.
    with pytest.raises(LookupError):
        await stop_procedure(runtime=runtime, run_id=UUID(run_id), actor="user_stranger")
    stopped = await stop_procedure(runtime=runtime, run_id=UUID(run_id), actor=USER)
    assert stopped["status"] == "stopped" and stopped["cancellation_pending"] is False
    assert stopped["notice"] == "Stopped. 1 message had gone out. 2 waiting won't be sent."
    handle.cancel.assert_awaited()
    assert [r["status"] for r in await rows(f, run_id)] == ["sent", "lapsed", "lapsed"]
    assert (await f.db.get_run(UUID(run_id))).status.value == "stopped"
    # The workflow's next step refuses, and its failure handler leaves the stop as it is.
    with pytest.raises(ApplicationError, match="no longer active"):
        await acts.next(run_id)
    await acts.failure(run_id)
    assert (await f.db.get_run(UUID(run_id))).status.value == "stopped"
    assert len(cloud.calls) == 1
    # Stopping again changes nothing.
    again = await stop_procedure(runtime=runtime, run_id=UUID(run_id), actor=USER)
    assert again["status"] == "stopped"
