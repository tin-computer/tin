"""Replay the open workflows against a release before it goes live.

A deploy no longer waits for running work, so the workflows that are open while it happens
(a blog post waiting days for review, a weekly organic loop) continue on the new code. If
that code schedules a different command than a history already holds, for example a step
added without `workflow.patched`, the new worker fails the workflow's task on every retry
and the run hangs. activate_release.sh runs `tin-lite replay-check` from the new release
first and stops the deploy, with nothing switched, when any open workflow would not replay.

Histories hold identifiers and small control facts only (AGENTS.md, Durable execution), so
reading them here is the same access the worker has.
"""

from __future__ import annotations

import asyncio
import re
from collections import defaultdict
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from temporalio.client import Client, WorkflowHistory
from temporalio.runtime import LoggingConfig, Runtime, TelemetryConfig, TelemetryFilter
from temporalio.worker import Replayer

from tin_lite.activity_lanes import ActivityLaneInterceptor, workflow_runner
from tin_lite.failure_interceptor import FailureClassificationInterceptor
from tin_lite.workflows import registered_workflows

# Runaway guards, far above today's open workflows (a few hundred at most).
MAX_WORKFLOWS = 5000
BUDGET_SECONDS = 300
ERROR_CHARS = 300
# Workflows named per distinct failure; the rest are counted.
NAMED_PER_FAILURE = 3

# Exit codes for activate_release.sh.
COMPATIBLE = 0
INCOMPATIBLE = 1
UNCHECKED = 2


@dataclass(frozen=True)
class ReplayFailure:
    workflow_type: str
    workflow_id: str
    run_id: str
    error: str


@dataclass
class ReplayReport:
    replayed: int = 0
    failures: list[ReplayFailure] = field(default_factory=list)
    # The check stopped before replaying every open workflow (the guard or the budget).
    incomplete: str | None = None

    @property
    def exit_code(self) -> int:
        if self.failures:
            return INCOMPATIBLE
        return UNCHECKED if self.incomplete else COMPATIBLE


def open_query(task_queue: str) -> str:
    # Children run on the same queue; other environments sharing the namespace use theirs.
    return f'ExecutionStatus = "Running" AND TaskQueue = "{task_queue}"'


def replayer() -> Replayer:
    """The same workflows, sandbox and interceptors the release's worker registers."""
    return Replayer(
        workflows=registered_workflows(),
        workflow_runner=workflow_runner(),
        interceptors=[ActivityLaneInterceptor(), FailureClassificationInterceptor()],
    )


def quiet_temporal_logs() -> None:
    """Keep the SDK core from logging every failed replay a second time, as a warning."""
    Runtime.set_default(
        Runtime(
            telemetry=TelemetryConfig(
                logging=LoggingConfig(
                    filter=TelemetryFilter(core_level="ERROR", other_level="ERROR")
                )
            )
        ),
        error_if_already_set=False,
    )


# The SDK wraps the reason ("[TMPRL1100] Nondeterminism error: ...") in a Rust debug dump.
_MESSAGE = re.compile(r'message: "((?:[^"\\]|\\.)*)"')


def _first_line(error: BaseException) -> str:
    text = str(error).strip()
    found = _MESSAGE.search(text)
    if found:
        line = found.group(1)
    else:
        lines = text.splitlines()
        line = lines[0] if lines else type(error).__name__
    return line[:ERROR_CHARS]


async def replay_histories(
    histories: AsyncIterator[WorkflowHistory], report: ReplayReport
) -> ReplayReport:
    async with replayer().workflow_replay_iterator(histories) as results:
        async for result in results:
            report.replayed += 1
            failure = result.replay_failure
            if failure is None:
                continue
            history = result.history
            first = history.events[0] if history.events else None
            workflow_type = (
                first.workflow_execution_started_event_attributes.workflow_type.name
                if first is not None
                else "unknown"
            )
            run_id = (
                first.workflow_execution_started_event_attributes.original_execution_run_id
                if first is not None
                else ""
            )
            report.failures.append(
                ReplayFailure(
                    workflow_type=workflow_type,
                    workflow_id=history.workflow_id,
                    run_id=run_id,
                    error=_first_line(failure),
                )
            )
    return report


async def replay_open_workflows(
    client: Client,
    *,
    task_queue: str,
    max_workflows: int = MAX_WORKFLOWS,
    budget_seconds: float = BUDGET_SECONDS,
) -> ReplayReport:
    report = ReplayReport()
    executions = client.list_workflows(open_query(task_queue), limit=max_workflows)
    try:
        async with asyncio.timeout(budget_seconds):
            await replay_histories(executions.map_histories(), report)
    except TimeoutError:
        report.incomplete = f"stopped after {budget_seconds:g}s"
        return report
    if report.replayed >= max_workflows:
        report.incomplete = f"checked the first {max_workflows} open workflows only"
    return report


def render(report: ReplayReport) -> str:
    lines = [f"replayed {report.replayed} open workflows against this release"]
    if report.failures:
        lines.append(
            f"{len(report.failures)} would not replay; the new code must keep their history"
            " (wrap the changed step in workflow.patched):"
        )
        grouped: dict[tuple[str, str], list[ReplayFailure]] = defaultdict(list)
        for failure in report.failures:
            grouped[(failure.workflow_type, failure.error)].append(failure)
        for (workflow_type, error), failures in grouped.items():
            lines.append(f"  {len(failures)} {workflow_type}: {error}")
            for failure in failures[:NAMED_PER_FAILURE]:
                lines.append(f"    {failure.workflow_id} ({failure.run_id})")
            if len(failures) > NAMED_PER_FAILURE:
                lines.append(f"    and {len(failures) - NAMED_PER_FAILURE} more")
    if report.incomplete:
        lines.append(f"the check is incomplete: {report.incomplete}")
    return "\n".join(lines)
