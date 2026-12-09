"""The deploy's replay check: recorded histories replay, an incompatible change is named."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

from temporalio import workflow
from temporalio.client import WorkflowHistory
from test_temporal_replay import ACCEPTED_HISTORIES

from tin_lite import replay_check
from tin_lite.replay_check import (
    COMPATIBLE,
    INCOMPATIBLE,
    UNCHECKED,
    ReplayFailure,
    ReplayReport,
    open_query,
    render,
    replay_histories,
)
from tin_lite.workflows import CodexProcedureWorkflow

FIXTURES = Path(__file__).parent / "fixtures"
PROCEDURE_HISTORY = FIXTURES / "codex_procedure_history.json"
PROCEDURE_ID = "codex.procedure:probe"


def history(path: Path, workflow_id: str) -> WorkflowHistory:
    return WorkflowHistory.from_json(workflow_id, json.loads(path.read_text()))


async def histories(*items: WorkflowHistory):
    for item in items:
        yield item


# Unsandboxed: the sandbox would re-import this test module and its fixtures.
@workflow.defn(name="codex.procedure", sandboxed=False)
class ProcedureWithAStepInFront:
    """A procedure that schedules a new step first, without workflow.patched."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        await workflow.execute_activity(
            "a_new_step_nobody_patched",
            run_id,
            start_to_close_timeout=timedelta(minutes=1),
        )


async def test_recorded_histories_replay_against_the_registered_workflows():
    recorded = [history(path, workflow_id) for _, workflow_id, path in ACCEPTED_HISTORIES]
    report = await replay_histories(histories(*recorded), ReplayReport())
    assert report.replayed == len(recorded)
    assert report.failures == []
    assert report.exit_code == COMPATIBLE


async def test_a_step_added_without_a_patch_is_named(monkeypatch):
    monkeypatch.setattr(replay_check, "registered_workflows", lambda: [ProcedureWithAStepInFront])
    report = await replay_histories(
        histories(history(PROCEDURE_HISTORY, PROCEDURE_ID)), ReplayReport()
    )
    assert report.replayed == 1
    assert report.exit_code == INCOMPATIBLE
    [failure] = report.failures
    assert failure.workflow_type == "codex.procedure"
    assert failure.workflow_id == PROCEDURE_ID
    assert failure.run_id
    assert "\n" not in failure.error and len(failure.error) <= replay_check.ERROR_CHARS
    text = render(report)
    assert "1 would not replay" in text and "workflow.patched" in text
    assert PROCEDURE_ID in text


async def test_a_workflow_type_the_release_dropped_is_named(monkeypatch):
    kept = [w for w in replay_check.registered_workflows() if w is not CodexProcedureWorkflow]
    monkeypatch.setattr(replay_check, "registered_workflows", lambda: kept)
    report = await replay_histories(
        histories(history(PROCEDURE_HISTORY, PROCEDURE_ID)), ReplayReport()
    )
    assert report.exit_code == INCOMPATIBLE
    assert report.failures[0].workflow_type == "codex.procedure"


def test_failures_are_grouped_with_the_reason_only():
    reason = (
        "[TMPRL1100] Nondeterminism error: Non-deprecated patch marker encountered for change"
        " codex-procedure-trusted-preparation-v1, but there is no corresponding change command!"
    )
    error = RuntimeError(
        'Workflow activation completion failed: Failure { failure: Some(Failure { message: "'
        + reason
        + '", source: "", stack_trace: "" }) }'
    )
    assert replay_check._first_line(error) == reason[: replay_check.ERROR_CHARS]
    failures = [
        ReplayFailure("codex.procedure", f"codex.procedure:{n}", f"run-{n}", reason)
        for n in range(5)
    ]
    text = render(ReplayReport(replayed=9, failures=failures))
    assert text.count(reason) == 1
    assert "5 codex.procedure:" in text and "and 2 more" in text
    assert "codex.procedure:0 (run-0)" in text and "codex.procedure:4" not in text


def test_exit_codes_and_query():
    assert ReplayReport(replayed=3).exit_code == COMPATIBLE
    assert ReplayReport(replayed=3, incomplete="stopped after 300s").exit_code == UNCHECKED
    failing = ReplayReport(
        replayed=3,
        failures=[ReplayFailure("t", "id", "run", "boom")],
        incomplete="stopped after 300s",
    )
    assert failing.exit_code == INCOMPATIBLE
    assert open_query("tin-lite-checkpoint-a") == (
        'ExecutionStatus = "Running" AND TaskQueue = "tin-lite-checkpoint-a"'
    )
    assert "incomplete" in render(ReplayReport(replayed=0, incomplete="x"))
