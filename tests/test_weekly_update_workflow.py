"""client.weekly_update in Temporal: identifier-only history, one approval before Slack, an
unanswered review closing unposted, Slack never failing the run, a failed writer failing it.
Activities are stubs by name; the writer is a stub child workflow."""

from __future__ import annotations

import json
from uuid import uuid4

import pytest
from temporalio import activity, workflow
from temporalio.client import WorkflowFailureError
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tin_lite.workflows import WeeklyUpdateWorkflow


@workflow.defn(name="codex.procedure")
class Writer:
    @workflow.run
    async def run(self, child_id: str) -> None:
        if child_id.startswith("fail"):
            raise ApplicationError("Synthetic writer failure", non_retryable=True)


def stubs(calls: list, *, writer_fails=False, slack_breaks=False, retry=False, automatic=None):
    def note(name, value):
        calls.append((name, value))

    @activity.defn(name="weekly_update_prepare")
    async def prepare(run_id):
        note("prepare", run_id)
        return {"week_start": "2026-12-07"}

    @activity.defn(name="weekly_update_gather")
    async def gather(run_id):
        note("gather", run_id)
        return {"sources": 6}

    @activity.defn(name="weekly_update_writer_start")
    async def writer_start(run_id):
        note("writer_start", run_id)
        child = f"{'fail' if writer_fails else 'ok'}-{uuid4()}"
        return {"run_id": child, "executor": "codex.procedure", "temporal_workflow_id": child}

    @activity.defn(name="weekly_update_writer_retry")
    async def writer_retry(argument):
        note("writer_retry", argument)
        if retry and argument["attempt"] == 2:
            child = f"ok-{uuid4()}"
            return {
                "run_id": child,
                "executor": "codex.procedure",
                "temporal_workflow_id": child,
                "attempt": 2,
            }
        return {}

    @activity.defn(name="weekly_update_collect")
    async def collect(run_id):
        note("collect", run_id)
        if writer_fails and not retry:
            raise ApplicationError(
                "The writer failed.",
                {"tin_failure": {"kind": "explained", "message": "The writer failed."}},
                non_retryable=True,
            )
        return {"highlights": 5, "unusable": False}

    @activity.defn(name="weekly_update_publish")
    async def publish(run_id):
        note("publish", run_id)
        return {"chart": True, "revision": "a" * 40}

    @activity.defn(name="weekly_update_request_review")
    async def request_review(run_id):
        note("request_review", run_id)
        # None is what runs from before the `posting` input recorded.
        return None if automatic is None else {"automatic": automatic}

    @activity.defn(name="weekly_update_expire")
    async def expire(run_id):
        note("expire", run_id)
        return True

    @activity.defn(name="weekly_update_record_approval")
    async def record_approval(run_id):
        note("record_approval", run_id)
        return {"chart": True, "edited": False}

    @activity.defn(name="weekly_update_post")
    async def post(run_id):
        note("post", run_id)
        if slack_breaks:
            raise ApplicationError("Synthetic Slack crash", non_retryable=True)
        return {"outcome": "sent"}

    @activity.defn(name="weekly_update_finish")
    async def finish(run_id):
        note("finish", run_id)

    @activity.defn(name="weekly_update_failure")
    async def failure(argument):
        note("failure", argument)

    return [
        prepare,
        gather,
        writer_start,
        writer_retry,
        collect,
        publish,
        request_review,
        expire,
        record_approval,
        post,
        finish,
        failure,
    ]


async def execute(run_id: str, activities, *, fails=False, decide="approve"):
    async with await WorkflowEnvironment.start_time_skipping() as env:
        queue = f"weekly-update-{uuid4()}"
        async with Worker(
            env.client,
            task_queue=queue,
            workflows=[WeeklyUpdateWorkflow, Writer],
            activities=activities,
        ):
            handle = await env.client.start_workflow(
                WeeklyUpdateWorkflow.run,
                run_id,
                id=f"client.weekly_update:{run_id}",
                task_queue=queue,
            )
            if decide == "approve":
                await handle.signal("approve")
            elif decide == "discard":
                await handle.cancel()
            if fails:
                with pytest.raises(WorkflowFailureError):
                    await handle.result()
            else:
                await handle.result()
            history = await handle.fetch_history()
    await Replayer(workflows=[WeeklyUpdateWorkflow]).replay_workflow(history)
    return history


async def test_a_week_runs_its_steps_with_identifiers_only_in_history():
    run_id, calls = str(uuid4()), []
    history = await execute(run_id, stubs(calls))
    assert [name for name, _ in calls] == [
        "prepare",
        "gather",
        "writer_start",
        "writer_retry",
        "collect",
        "publish",
        "request_review",
        "record_approval",
        "post",
        "finish",
    ]
    for event in history.events:
        if event.HasField("activity_task_scheduled_event_attributes"):
            payload = json.loads(
                event.activity_task_scheduled_event_attributes.input.payloads[0].data
            )
            assert payload in (run_id, {"run_id": run_id, "attempt": 2})


async def test_slack_breaking_never_fails_the_run():
    calls = []
    await execute(str(uuid4()), stubs(calls, slack_breaks=True))
    assert [name for name, _ in calls][-2:] == ["post", "finish"]


async def test_a_temporary_writer_failure_gets_another_writer():
    calls = []
    await execute(str(uuid4()), stubs(calls, writer_fails=True, retry=True))
    retries = [value["attempt"] for name, value in calls if name == "writer_retry"]
    assert retries == [2, 3]
    assert "finish" in [name for name, _ in calls]


async def test_a_failed_writer_fails_the_run():
    calls = []
    await execute(str(uuid4()), stubs(calls, writer_fails=True), fails=True)
    names = [name for name, _ in calls]
    assert names[-1] == "failure" and "publish" not in names


async def test_an_unanswered_review_closes_without_posting():
    calls = []
    await execute(str(uuid4()), stubs(calls), decide=None)
    names = [name for name, _ in calls]
    assert names[-2:] == ["request_review", "expire"]
    assert "post" not in names and "failure" not in names


async def test_a_discarded_review_records_no_failure():
    calls = []
    await execute(str(uuid4()), stubs(calls), decide="discard", fails=True)
    names = [name for name, _ in calls]
    assert "post" not in names and "failure" not in names


async def test_an_update_set_to_post_on_its_own_never_waits():
    calls = []
    await execute(str(uuid4()), stubs(calls, automatic=True), decide=None)
    assert [name for name, _ in calls][-4:] == [
        "request_review",
        "record_approval",
        "post",
        "finish",
    ]


async def test_an_automatic_update_held_for_a_person_waits_like_any_other():
    calls = []
    await execute(str(uuid4()), stubs(calls, automatic=False), decide=None)
    names = [name for name, _ in calls]
    assert names[-1] == "expire" and "post" not in names
