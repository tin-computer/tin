from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime, timedelta

from temporalio import workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import (
    ActivityError,
    ApplicationError,
    ChildWorkflowError,
    WorkflowAlreadyStartedError,
    is_cancelled_exception,
)

from tin_lite.codex_execution import (
    ProjectCodexExecution,
    execute_codex_slice,
    execute_project_codex,
)
from tin_lite.domain import (
    AI_VISIBILITY_WORKFLOW_NAME,
    AWESOME_SUBMIT_WORKFLOW_NAME,
    CAMPAIGNS_LONGEST_WAIT,
    CAMPAIGNS_SEND_STEPS,
    CODEX_PROCEDURE_EXECUTOR,
    CREATIVE_CHARACTER_WORKFLOW_NAME,
    CRM_SYNC_WORKFLOW_NAME,
    EMAIL_CAMPAIGN_WORKFLOW_NAME,
    GROWTH_REPORT_WORKFLOW_NAME,
    HUBSPOT_HANDOVER_WORKFLOW_NAME,
    LINKEDIN_CAMPAIGN_WORKFLOW_NAME,
    LINKEDIN_CONNECTIONS_WORKFLOW_NAME,
    LINKEDIN_ENGAGERS_WORKFLOW_NAME,
    LINKEDIN_FEED_WORKFLOW_NAME,
    LINKEDIN_INBOX_WORKFLOW_NAME,
    LINKEDIN_LISTEN_CHECKPOINTS,
    LINKEDIN_LISTEN_READ_ATTEMPTS,
    LINKEDIN_LISTEN_WORKFLOW_NAME,
    LINKEDIN_MESSAGES_STEPS,
    LINKEDIN_MESSAGES_WORKFLOW_NAME,
    LINKEDIN_PROFILE_VIEWERS_WORKFLOW_NAME,
    LINKEDIN_REQUESTS_STEPS,
    LINKEDIN_REQUESTS_WORKFLOW_NAME,
    LINKEDIN_RESULTS_WORKFLOW_NAME,
    MEETING_TASKS_WORKFLOW_NAME,
    PAID_ADS_ASSESSMENT_WORKFLOW_NAME,
    PAID_ADS_LAUNCH_WORKFLOW_NAME,
    PAID_ADS_MONITOR_WORKFLOW_NAME,
    PAYMENT_RECOVERY_DECISION_DAYS,
    PAYMENT_RECOVERY_WORKFLOW_NAME,
    PEOPLE_RATE_WORKFLOW_NAME,
    PREREQUISITE_WAIT_MEMO,
    PREREQUISITE_WAIT_MINUTES,
    PROJECT_MEMORY_WORKFLOW_NAME,
    PROJECT_TASK_WORKFLOW_NAME,
    RB2B_VISITOR_WORKFLOW_NAME,
    SCAN_REPORT_WORKFLOW_NAME,
    SITE_HEALTH_WORKFLOW_NAME,
    VISIBILITY_AUDIT_WORKFLOW_NAME,
    WEEKLY_BRIEF_WORKFLOW_NAME,
    WEEKLY_UPDATE_REVIEW_DAYS,
    WORKFLOW_NAME,
)
from tin_lite.failures import classify_workflow_cause, failure_payload
from tin_lite.intel_x_seed_flow import WORKFLOW_NAME as INTEL_X_SEED_WORKFLOW_NAME
from tin_lite.intel_x_seed_flow import run_seed as run_intel_x_seed

FAILURE_REASON_LIMIT = 600
PREREQUISITE_POLL_INTERVAL = timedelta(seconds=30)


def _innermost(exc: BaseException) -> BaseException:
    cause: BaseException = exc
    depth = 0
    while (
        isinstance(cause, (ActivityError, ChildWorkflowError))
        and cause.cause is not None
        and depth < 8
    ):
        cause = cause.cause
        depth += 1
    return cause


def failure_fields(exc: BaseException) -> dict:
    """What a failure activity stores: the founder-safe reason for the innermost cause, its
    kind, and the raw text for operators only (see failures.py)."""
    failure, raw = classify_workflow_cause(_innermost(exc))
    return failure_payload(failure, raw or "workflow failed")


FAILURE_REASON_PATCH = "failure-reason-v1"


def failure_input(run_id: str, exc: BaseException) -> str | dict:
    """A run-ID-only failure activity's argument. Since failure-reason-v1 it also carries the
    classified cause, so the run can say what the founder can fix instead of a fixed line."""
    if workflow.patched(FAILURE_REASON_PATCH):
        return {"run_id": run_id, **failure_fields(exc)}
    return run_id


def failure_reason(exc: BaseException) -> str:
    """The founder-safe reason for the innermost cause."""
    return failure_fields(exc)["reason"][:FAILURE_REASON_LIMIT]


async def wait_for_prerequisites(run_id: str) -> None:
    """Hold a new run, with no compute, until the prerequisite runs it waits for have ended.

    Admission sets the memo only when a prerequisite's upstream run was still in progress, so
    earlier histories and ordinary runs never reach the patch or its activity. The activity
    polls durable run state; after the runs finish or the wait reaches its limit it re-checks
    the prerequisites, pins what it found, and fails a run whose required prerequisite is
    still missing before any work starts.
    """
    if not workflow.memo_value(PREREQUISITE_WAIT_MEMO, default=None):
        return
    if not workflow.patched("prerequisite-wait-v1"):
        return
    deadline = workflow.now() + timedelta(minutes=PREREQUISITE_WAIT_MINUTES)
    while await workflow.execute_activity(
        "prerequisite_wait",
        {"run_id": run_id, "final": workflow.now() >= deadline},
        start_to_close_timeout=timedelta(minutes=1),
        retry_policy=RetryPolicy(maximum_attempts=5),
    ):
        await workflow.sleep(PREREQUISITE_POLL_INTERVAL)


@workflow.defn(name="tin.scheduled_dispatch")
class ScheduledDispatchWorkflow:
    @workflow.run
    async def run(self, project_workflow_id: str) -> None:
        dispatched = await workflow.execute_activity(
            "dispatch_scheduled_workflow",
            {
                "project_workflow_id": project_workflow_id,
                "occurrence_id": workflow.info().workflow_id,
                "scheduled_for": workflow.now().isoformat(),
            },
            start_to_close_timeout=timedelta(minutes=1),
            retry_policy=RetryPolicy(maximum_attempts=5),
        )
        # Older completed histories always contain run_id, so this remains replay-compatible.
        if "run_id" not in dispatched:
            return
        # Only runs admitted behind a running prerequisite carry a memo; histories recorded
        # before it keep starting their child exactly as they did.
        awaited = dispatched.get("prerequisite_wait")
        await workflow.execute_child_workflow(
            str(dispatched["executor"]),
            str(dispatched["run_id"]),
            id=str(dispatched["temporal_workflow_id"]),
            task_queue=workflow.info().task_queue,
            **({"memo": {PREREQUISITE_WAIT_MEMO: awaited}} if awaited else {}),
        )


@workflow.defn(name=WORKFLOW_NAME)
class DesignMdWorkflow:
    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            if workflow.patched("project-codex-design-v1"):
                await execute_project_codex(run_id, "design")
            else:
                await execute_codex_slice({"run_id": run_id, "kind": "design"})
            await workflow.execute_activity(
                "commit_design_canonically",
                run_id,
                start_to_close_timeout=timedelta(minutes=3),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            await workflow.execute_activity(
                "project_design_result",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "project_design_failure",
                {"run_id": run_id, **failure_fields(exc)},
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name=PROJECT_MEMORY_WORKFLOW_NAME)
class ProjectMemoryWorkflow:
    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            # One model call that may wait 10 minutes.
            await workflow.execute_activity(
                "garden_project_memory",
                run_id,
                start_to_close_timeout=timedelta(minutes=12),
                schedule_to_close_timeout=timedelta(minutes=40),
                heartbeat_timeout=timedelta(seconds=20),
                retry_policy=RetryPolicy(
                    maximum_attempts=3,
                    maximum_interval=timedelta(seconds=10),
                ),
            )
            await workflow.execute_activity(
                "project_memory_result",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "project_memory_failure",
                {"run_id": run_id, **failure_fields(exc)},
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name=SCAN_REPORT_WORKFLOW_NAME)
class ScanReportWorkflow:
    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            # One model call that may wait 10 minutes.
            await workflow.execute_activity(
                "generate_scan_report",
                run_id,
                start_to_close_timeout=timedelta(minutes=12),
                schedule_to_close_timeout=timedelta(minutes=40),
                heartbeat_timeout=timedelta(seconds=20),
                retry_policy=RetryPolicy(
                    maximum_attempts=3,
                    maximum_interval=timedelta(seconds=10),
                ),
            )
            await workflow.execute_activity(
                "project_scan_result",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "project_scan_failure",
                {"run_id": run_id, **failure_fields(exc)},
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name=SITE_HEALTH_WORKFLOW_NAME)
class SiteHealthWorkflow:
    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            await workflow.execute_activity(
                "draft_site_health_improvement",
                run_id,
                start_to_close_timeout=timedelta(minutes=15),
                schedule_to_close_timeout=timedelta(minutes=30),
                heartbeat_timeout=timedelta(seconds=20),
                retry_policy=RetryPolicy(
                    maximum_attempts=3,
                    maximum_interval=timedelta(seconds=10),
                ),
            )
            await workflow.execute_activity(
                "open_site_health_pull_request",
                run_id,
                start_to_close_timeout=timedelta(minutes=10),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            await workflow.execute_activity(
                "project_site_health_result",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "project_site_health_failure",
                {"run_id": run_id, **failure_fields(exc)},
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name="organic.audit")
class OrganicAuditWorkflow:
    def __init__(self) -> None:
        self._stopped = False

    @workflow.signal(name="stop")
    async def stop(self) -> None:
        self._stopped = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            await workflow.execute_activity(
                "organic_prepare",
                run_id,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=RetryPolicy(
                    maximum_attempts=5, maximum_interval=timedelta(seconds=30)
                ),
            )
            try:
                await workflow.execute_activity(
                    "organic_start_crawl",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=5),
                    retry_policy=RetryPolicy(
                        maximum_attempts=5, maximum_interval=timedelta(seconds=30)
                    ),
                )
            except Exception:
                # Component failure yields explicit missing evidence, not a second
                # crawl or an invented clean bill of health.
                await workflow.execute_activity(
                    "organic_end_crawl",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=2),
                    retry_policy=RetryPolicy(maximum_attempts=3),
                )
            deadline = workflow.now() + timedelta(hours=1)
            for _ in range(120):
                if self._stopped or workflow.now() >= deadline:
                    break
                try:
                    done = await workflow.execute_activity(
                        "organic_poll_crawl",
                        run_id,
                        start_to_close_timeout=timedelta(minutes=2),
                        retry_policy=RetryPolicy(maximum_attempts=3),
                    )
                except Exception:
                    break
                if done:
                    break
                try:
                    await workflow.wait_condition(
                        lambda: self._stopped, timeout=timedelta(seconds=30)
                    )
                except TimeoutError:
                    pass
            await workflow.execute_activity(
                "organic_end_crawl",
                run_id,
                start_to_close_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            if self._stopped:
                return
            # Up to eight sequential model calls (two research attempts, then two drafts, blind
            # readings and reviews), each may wait 10 minutes.
            count = await workflow.execute_activity(
                "organic_prepare_panel",
                run_id,
                start_to_close_timeout=timedelta(minutes=85),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            for index in range(count):
                if self._stopped:
                    return
                # An answer and its judgment, each may wait 10 minutes.
                await workflow.execute_activity(
                    "organic_observe",
                    {"run_id": run_id, "index": index},
                    start_to_close_timeout=timedelta(minutes=25),
                    retry_policy=RetryPolicy(maximum_attempts=3),
                )
            if self._stopped:
                return
            # A content review and two branded answers, each may wait 10 minutes.
            await workflow.execute_activity(
                "organic_brand_checks",
                run_id,
                start_to_close_timeout=timedelta(minutes=35),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            if workflow.patched("organic-audit-ai-engines-v1"):
                await self._measure_ai_engines(run_id)
            await workflow.execute_activity(
                "organic_publish",
                run_id,
                start_to_close_timeout=timedelta(minutes=3),
                schedule_to_close_timeout=timedelta(days=7),
                retry_policy=RetryPolicy(
                    maximum_interval=timedelta(minutes=5),
                    non_retryable_error_types=["OutputConflictError", "ValueError"],
                ),
            )
            await workflow.execute_activity(
                "organic_project",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=10),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "organic_failure",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise

    async def _measure_ai_engines(self, run_id: str) -> None:
        """organic-audit-v13: the same questions on six AI engines (ai_answers_measure).

        Earlier policies return no stage. A measurement that fails leaves the audit to
        publish without it, and the report says it did not finish.
        """
        try:
            stage = await workflow.execute_activity(
                "organic_prepare_ai_engines",
                run_id,
                start_to_close_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(
                    maximum_attempts=5, maximum_interval=timedelta(seconds=30)
                ),
            )
            if not stage or self._stopped:
                return
            # The LLM Scraper's standard queue can take 45 minutes; the activity heartbeats.
            await workflow.execute_activity(
                "ai_answers_measure",
                {"run_id": run_id, "stage": stage},
                start_to_close_timeout=timedelta(minutes=60),
                heartbeat_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(maximum_attempts=3, maximum_interval=timedelta(minutes=1)),
            )
        except ActivityError:
            workflow.logger.warning(
                "AI engine measurement needs attention", extra={"run_id": run_id}
            )


@workflow.defn(name=VISIBILITY_AUDIT_WORKFLOW_NAME)
class VisibilityAuditWorkflow:
    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            # Three model phases (panel, answers, adjudication), each may wait 10 minutes.
            await workflow.execute_activity(
                "generate_visibility_audit",
                run_id,
                start_to_close_timeout=timedelta(minutes=35),
                schedule_to_close_timeout=timedelta(minutes=105),
                heartbeat_timeout=timedelta(seconds=20),
                retry_policy=RetryPolicy(
                    maximum_attempts=3,
                    maximum_interval=timedelta(seconds=10),
                ),
            )
            await workflow.execute_activity(
                "project_visibility_result",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "project_visibility_failure",
                {"run_id": run_id, **failure_fields(exc)},
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name=CREATIVE_CHARACTER_WORKFLOW_NAME)
class CharacterDesignWorkflow:
    """Design a brand character with prepared inputs and direct model calls; no sandbox."""

    def __init__(self) -> None:
        self._approved = False

    @workflow.signal(name="approve")
    async def approve(self) -> None:
        self._approved = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            # A draft, up to two repairs and a refinement, each may wait 10 minutes.
            await workflow.execute_activity(
                "character_design",
                run_id,
                start_to_close_timeout=timedelta(minutes=45),
                schedule_to_close_timeout=timedelta(minutes=90),
                retry_policy=RetryPolicy(
                    maximum_attempts=3,
                    maximum_interval=timedelta(seconds=10),
                ),
            )
            review_required = await workflow.execute_activity(
                "character_review",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            if review_required:
                await workflow.wait_condition(lambda: self._approved)
                await workflow.execute_activity(
                    "character_approval",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=1),
                    retry_policy=RetryPolicy(maximum_attempts=5),
                )
            await workflow.execute_activity(
                "character_project",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "character_failure",
                {"run_id": run_id, **failure_fields(exc)},
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name=PROJECT_TASK_WORKFLOW_NAME)
class ProjectTaskWorkflow:
    def __init__(self) -> None:
        self._resume = False
        self._approved = False
        self._stop = False

    @workflow.signal(name="resume")
    async def resume(self) -> None:
        self._resume = True

    @workflow.signal(name="approve")
    async def approve(self) -> None:
        self._approved = True

    @workflow.signal(name="stop")
    async def stop(self) -> None:
        self._stop = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        turn_number = 1
        try:
            while True:
                # Preserve the activity sequence of tasks predating child execution.
                if workflow.patched(f"project-codex-task-v1-{turn_number}"):
                    outcome = await execute_project_codex(
                        run_id,
                        "task_turn",
                        turn_number=turn_number,
                        stop_requested=lambda: self._stop,
                    )
                else:
                    outcome = await execute_codex_slice(
                        {"run_id": run_id, "kind": "task_turn", "turn_number": str(turn_number)}
                    )
                if outcome in {"completed", "stopped"}:
                    return
                if outcome == "continue":
                    turn_number += 1
                    continue
                if outcome == "review":
                    while True:
                        await workflow.wait_condition(
                            lambda: self._approved or self._resume or self._stop
                        )
                        if self._stop:
                            await workflow.execute_activity(
                                "record_project_task_stop",
                                run_id,
                                start_to_close_timeout=timedelta(minutes=1),
                                retry_policy=RetryPolicy(maximum_attempts=3),
                            )
                            return
                        if self._resume:
                            self._resume = False
                            self._approved = False
                            turn_number += 1
                            break
                        self._approved = False
                        apply_outcome = await workflow.execute_activity(
                            "apply_project_task_changes",
                            run_id,
                            start_to_close_timeout=timedelta(minutes=5),
                            retry_policy=RetryPolicy(maximum_attempts=5),
                        )
                        if apply_outcome in {None, "applied"}:
                            return
                        if apply_outcome != "retry":
                            raise RuntimeError("project task apply returned an unsupported outcome")
                    continue
                if outcome not in {"needs_input", "paused"}:
                    raise RuntimeError("project task returned an unsupported outcome")
                await workflow.wait_condition(lambda: self._resume or self._stop)
                if self._stop:
                    await workflow.execute_activity(
                        "record_project_task_stop",
                        run_id,
                        start_to_close_timeout=timedelta(minutes=1),
                        retry_policy=RetryPolicy(maximum_attempts=3),
                    )
                    return
                self._resume = False
                turn_number += 1
        except BaseException as exc:
            await workflow.execute_activity(
                "project_task_failure",
                {"run_id": run_id, **failure_fields(exc)},
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name="workflow.code")
class CodeWorkflow:
    def __init__(self):
        self._approved = False

    @workflow.signal(name="approve")
    async def approve(self):
        self._approved = True

    @workflow.run
    async def run(self, run_id: str):
        try:
            # Code uses the same bounded compute worker as procedures and task turns.
            await execute_project_codex(run_id, "code")
            await workflow.execute_activity(
                "publish_code_workflow",
                run_id,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            review = await workflow.execute_activity(
                "review_code_workflow",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            if review:
                await workflow.wait_condition(lambda: self._approved)
                await workflow.execute_activity(
                    "approve_code_workflow",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=1),
                    retry_policy=RetryPolicy(maximum_attempts=5),
                )
            await workflow.execute_activity(
                "project_code_workflow",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "fail_code_workflow",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name=CODEX_PROCEDURE_EXECUTOR)
class CodexProcedureWorkflow:
    def __init__(self) -> None:
        self._approved = False
        self._revision_commands: list[str] = []
        self._seen_revision_commands: set[str] = set()

    @workflow.signal(name="request_revision")
    def request_revision(self, command_id: str) -> None:
        if command_id not in self._seen_revision_commands:
            self._seen_revision_commands.add(command_id)
            self._revision_commands.append(command_id)

    @workflow.signal(name="approve")
    async def approve(self) -> None:
        self._approved = True

    @workflow.run
    async def run(self, run_id: str) -> str | None:
        delivery_enabled = workflow.patched("reviewed-content-delivery-v1")
        try:
            await wait_for_prerequisites(run_id)
            if workflow.patched("codex-procedure-trusted-preparation-v1"):
                handled = await workflow.execute_activity(
                    "prepare_codex_procedure",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=15),
                    heartbeat_timeout=timedelta(seconds=20),
                    retry_policy=RetryPolicy(maximum_attempts=3),
                )
                if handled:
                    return
            if workflow.patched("project-codex-procedure-v1"):
                await execute_project_codex(run_id, "procedure")
            else:
                await execute_codex_slice({"run_id": run_id, "kind": "procedure"})
            await workflow.execute_activity(
                "commit_codex_procedure_artifact",
                run_id,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            if workflow.patched("procedure-merge-v1"):
                # A blog post whose saved input asks for it is merged once the site's own
                # build passes; every other procedure returns at once. The pull request is
                # already open, so a merge Tin can't confirm never fails the run.
                try:
                    await workflow.execute_activity(
                        "merge_codex_procedure_pull_request",
                        run_id,
                        start_to_close_timeout=timedelta(minutes=20),
                        heartbeat_timeout=timedelta(minutes=2),
                        retry_policy=RetryPolicy(maximum_attempts=3),
                    )
                except ActivityError:
                    pass
            if workflow.patched("procedure-announce-v1"):
                # A drafted blog post is announced in the client's Slack channel once its
                # pull request is open; every other procedure returns at once.
                # The post is already delivered, so a note that can't be sent never fails it.
                try:
                    await workflow.execute_activity(
                        "announce_codex_procedure_result",
                        run_id,
                        start_to_close_timeout=timedelta(minutes=10),
                        heartbeat_timeout=timedelta(minutes=2),
                        retry_policy=RetryPolicy(maximum_attempts=3),
                    )
                except ActivityError:
                    pass
            if workflow.patched("procedure-share-v1"):
                # A live blog post's pitches go out from Tin's own accounts, and what is left
                # for a person goes to Tin's channel (blog_share); every other procedure returns
                # at once. The post is delivered, so nothing here fails it.
                try:
                    await workflow.execute_activity(
                        "share_codex_procedure_result",
                        run_id,
                        start_to_close_timeout=timedelta(minutes=40),
                        heartbeat_timeout=timedelta(minutes=2),
                        retry_policy=RetryPolicy(maximum_attempts=3),
                    )
                except ActivityError:
                    pass
            review_required = await workflow.execute_activity(
                "request_codex_procedure_review",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            if review_required:
                await workflow.wait_condition(lambda: self._approved or self._revision_commands)
                if self._revision_commands:
                    # This branch exists only after the new signal: existing histories
                    # keep their exact activity sequence. The replaced run never enters
                    # the old approval, success or delivery path.
                    while True:
                        command_id = self._revision_commands.pop(0)
                        child = await workflow.execute_activity(
                            "receive_workflow_revision",
                            {"run_id": run_id, "command_id": command_id},
                            start_to_close_timeout=timedelta(minutes=1),
                            retry_policy=RetryPolicy(maximum_attempts=5),
                        )
                        if child.get("stopped"):
                            raise asyncio.CancelledError()
                        try:
                            result = await workflow.execute_child_workflow(
                                CodexProcedureWorkflow.run,
                                child["run_id"],
                                id=child["temporal_workflow_id"],
                                task_queue=workflow.info().task_queue,
                            )
                            return result or child["run_id"]
                        except ChildWorkflowError as exc:
                            if is_cancelled_exception(exc):
                                raise asyncio.CancelledError() from exc
                            # The failed revision is visible in Postgres. Only another
                            # accepted user command buys another execution; never retry
                            # an uncertain supplier attempt by rerunning the ancestor.
                            await workflow.wait_condition(lambda: bool(self._revision_commands))
                await workflow.execute_activity(
                    "record_codex_procedure_approval",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=1),
                    retry_policy=RetryPolicy(maximum_attempts=5),
                )
            await workflow.execute_activity(
                "project_codex_procedure_result",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "project_codex_procedure_failure",
                {"run_id": run_id, **failure_fields(exc)},
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise

        if delivery_enabled:
            try:
                await execute_content_delivery(run_id)
            except ActivityError:
                # The approved artifact remains successful and readable. Delivery has
                # its own receipted outcome and can be retried without running Codex.
                workflow.logger.warning(
                    "Content delivery needs attention", extra={"run_id": run_id}
                )


async def execute_content_delivery(run_id: str) -> None:
    await workflow.execute_activity(
        "deliver_content_draft",
        run_id,
        # A refresh downloads and rebuilds the repository snapshot (up to a 1 GB tarball and
        # a 250 MB snapshot) on a shared-core switchboard before it commits.
        start_to_close_timeout=timedelta(minutes=15),
        heartbeat_timeout=timedelta(seconds=20),
        retry_policy=RetryPolicy(maximum_attempts=3),
    )


@workflow.defn(name="tin.content_draft_delivery")
class ContentDraftDeliveryWorkflow:
    """Retry one approved draft's delivery, without recreating the draft run."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        await execute_content_delivery(run_id)


@workflow.defn(name=WEEKLY_BRIEF_WORKFLOW_NAME)
class WeeklyBriefWorkflow:
    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            # One model call that may wait 10 minutes.
            await workflow.execute_activity(
                "generate_weekly_brief",
                run_id,
                start_to_close_timeout=timedelta(minutes=12),
                schedule_to_close_timeout=timedelta(minutes=40),
                heartbeat_timeout=timedelta(seconds=20),
                retry_policy=RetryPolicy(
                    maximum_attempts=3,
                    maximum_interval=timedelta(seconds=10),
                ),
            )
            await workflow.execute_activity(
                "project_weekly_brief_result",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "project_weekly_brief_failure",
                {"run_id": run_id, **failure_fields(exc)},
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name="outreach.email_recipient")
class EmailRecipientWorkflow:
    @workflow.run
    async def run(self, recipient_id: str) -> None:
        try:
            while True:
                wait_seconds = await workflow.execute_activity(
                    "reserve_email_campaign_delivery",
                    {"recipient_id": recipient_id, "stage": "initial"},
                    start_to_close_timeout=timedelta(minutes=1),
                    retry_policy=RetryPolicy(maximum_attempts=5),
                )
                if wait_seconds <= 0:
                    break
                await workflow.sleep(timedelta(seconds=wait_seconds))
            await workflow.execute_activity(
                "send_email_campaign_recipient",
                {"recipient_id": recipient_id, "stage": "initial"},
                start_to_close_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            delay_days = await workflow.execute_activity(
                "email_campaign_follow_up_delay",
                recipient_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            if delay_days > 0:
                await workflow.sleep(timedelta(days=delay_days))
                replied = await workflow.execute_activity(
                    "check_email_campaign_reply",
                    recipient_id,
                    start_to_close_timeout=timedelta(minutes=2),
                    retry_policy=RetryPolicy(maximum_attempts=5),
                )
                if not replied:
                    while True:
                        wait_seconds = await workflow.execute_activity(
                            "reserve_email_campaign_delivery",
                            {"recipient_id": recipient_id, "stage": "follow_up"},
                            start_to_close_timeout=timedelta(minutes=1),
                            retry_policy=RetryPolicy(maximum_attempts=5),
                        )
                        if wait_seconds <= 0:
                            break
                        await workflow.sleep(timedelta(seconds=wait_seconds))
                    await workflow.execute_activity(
                        "send_email_campaign_recipient",
                        {"recipient_id": recipient_id, "stage": "follow_up"},
                        start_to_close_timeout=timedelta(minutes=2),
                        retry_policy=RetryPolicy(maximum_attempts=5),
                    )
            await workflow.execute_activity(
                "complete_email_campaign_recipient",
                recipient_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "fail_email_campaign_recipient",
                {
                    "recipient_id": recipient_id,
                    "reason": f"{type(exc).__name__}: recipient workflow failed",
                },
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name=EMAIL_CAMPAIGN_WORKFLOW_NAME)
class EmailCampaignWorkflow:
    def __init__(self) -> None:
        self._approved = False

    @workflow.signal(name="approve")
    async def approve(self) -> None:
        self._approved = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            await workflow.execute_activity(
                "prepare_email_campaign",
                run_id,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            await workflow.execute_activity(
                "request_email_campaign_review",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            await workflow.wait_condition(lambda: self._approved)
            await workflow.execute_activity(
                "record_email_campaign_approval",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            recipient_ids = await workflow.execute_activity(
                "list_email_campaign_recipients",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
            children = []
            for recipient_id in recipient_ids:
                children.append(
                    await workflow.start_child_workflow(
                        EmailRecipientWorkflow.run,
                        recipient_id,
                        id=f"email-recipient:{recipient_id}",
                        task_queue=workflow.info().task_queue,
                    )
                )
            if workflow.patched("email-recipients-settle-alone-v1"):
                # A recipient that fails records it on its own row; the others keep sending.
                # Failing here would terminate every other recipient mid-campaign.
                await asyncio.gather(*children, return_exceptions=True)
            else:
                await asyncio.gather(*children)
            await workflow.execute_activity(
                "complete_email_campaign",
                run_id,
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=5),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "project_email_campaign_failure",
                {"run_id": run_id, **failure_fields(exc)},
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name=PAID_ADS_LAUNCH_WORKFLOW_NAME)
class PaidAdsLaunchWorkflow:
    """Prepare, gather, draft, then one founder approval before anything is created in Google
    Ads; apply and publish follow. A blocked launch settles with its setup note instead.
    Only the run identifier and a one-word mode enter history."""

    def __init__(self) -> None:
        self._approved = False
        self._stopped = False

    @workflow.signal(name="approve")
    async def approve(self) -> None:
        self._approved = True

    @workflow.signal(name="stop")
    async def stop(self) -> None:
        self._stopped = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def execute(name, argument=run_id, *, minutes, heartbeat=None):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=heartbeat) if heartbeat else None,
                retry_policy=RetryPolicy(
                    maximum_attempts=3, maximum_interval=timedelta(seconds=10)
                ),
            )

        try:
            await execute("paid_ads_launch_prepare", minutes=5)
            if self._stopped:
                return
            await execute("paid_ads_launch_gather", minutes=10, heartbeat=3)
            if self._stopped:
                return
            mode = await execute("paid_ads_launch_draft", minutes=20, heartbeat=6)
            if mode == "setup":
                await execute("paid_ads_launch_settle_setup", minutes=2)
                return
            if self._stopped:
                return
            await execute("paid_ads_launch_request_review", minutes=2)
            await workflow.wait_condition(lambda: self._approved or self._stopped)
            if self._stopped:
                return
            await execute("paid_ads_launch_record_approval", minutes=2)
            await execute("paid_ads_launch_apply", minutes=20, heartbeat=5)
            if self._stopped:
                return
            await execute("paid_ads_launch_publish", minutes=5)
        except BaseException as exc:
            if not self._stopped:
                await execute("paid_ads_launch_failure", failure_input(run_id, exc), minutes=2)
                raise


@workflow.defn(name=AWESOME_SUBMIT_WORKFLOW_NAME)
class AwesomeSubmitWorkflow:
    """Pin the report's submissions, read each list and place the entry, then one founder
    approval before anything is sent from the founder's GitHub account. Only the run
    identifier enters history."""

    def __init__(self) -> None:
        self._approved = False
        self._stopped = False

    @workflow.signal(name="approve")
    async def approve(self) -> None:
        self._approved = True

    @workflow.signal(name="stop")
    async def stop(self) -> None:
        self._stopped = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def execute(name, argument=run_id, *, minutes, heartbeat=None):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=heartbeat) if heartbeat else None,
                retry_policy=RetryPolicy(
                    maximum_attempts=3, maximum_interval=timedelta(seconds=30)
                ),
            )

        try:
            await execute("awesome_submit_prepare", minutes=2)
            if self._stopped:
                return
            await execute("awesome_submit_draft", minutes=10, heartbeat=3)
            if self._stopped:
                return
            await execute("awesome_submit_request_review", minutes=2)
            await workflow.wait_condition(lambda: self._approved or self._stopped)
            if self._stopped:
                return
            await execute("awesome_submit_record_approval", minutes=2)
            await execute("awesome_submit_apply", minutes=20, heartbeat=5)
            await execute("awesome_submit_publish", minutes=5)
        except BaseException as exc:
            if not self._stopped:
                await execute("awesome_submit_failure", failure_input(run_id, exc), minutes=2)
                raise


PAYMENT_RECOVERY_EXPIRY_PATCH = "payment-recovery-decision-expiry"
PAYMENT_RECOVERY_DECISION_WINDOW = timedelta(days=PAYMENT_RECOVERY_DECISION_DAYS)


@workflow.defn(name=PAYMENT_RECOVERY_WORKFLOW_NAME)
class PaymentRecoveryWorkflow:
    """Read Stripe and the mailbox, draft one email per customer, then one founder approval
    before any email is sent from the founder's Gmail. Only the run identifier enters
    history."""

    def __init__(self) -> None:
        self._approved = False
        self._stopped = False

    @workflow.signal(name="approve")
    async def approve(self) -> None:
        self._approved = True

    @workflow.signal(name="stop")
    async def stop(self) -> None:
        self._stopped = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def execute(name, argument=run_id, *, minutes, heartbeat=None):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=heartbeat) if heartbeat else None,
                retry_policy=RetryPolicy(
                    maximum_attempts=3, maximum_interval=timedelta(seconds=30)
                ),
            )

        try:
            await execute("payment_recovery_prepare", minutes=2)
            if self._stopped:
                return
            await execute("payment_recovery_gather", minutes=15, heartbeat=3)
            if self._stopped:
                return
            mode = await execute("payment_recovery_draft", minutes=10)
            if mode == "review":
                await execute("payment_recovery_request_review", minutes=2)
                # Runs started before the expiry wait without a deadline, as they always did.
                if workflow.patched(PAYMENT_RECOVERY_EXPIRY_PATCH):
                    try:
                        await workflow.wait_condition(
                            lambda: self._approved or self._stopped,
                            timeout=PAYMENT_RECOVERY_DECISION_WINDOW,
                        )
                    except TimeoutError:
                        # Unanswered, the Decision closes unsent so the next scheduled run
                        # can start. An approval already on its way wins: expiry refuses once
                        # a reviewer is recorded, and the run waits for that signal instead.
                        if not (self._approved or self._stopped):
                            if await execute("payment_recovery_expire", minutes=2):
                                return
                            await workflow.wait_condition(lambda: self._approved or self._stopped)
                else:
                    await workflow.wait_condition(lambda: self._approved or self._stopped)
                if self._stopped:
                    return
                await execute("payment_recovery_record_approval", minutes=2)
                await execute("payment_recovery_apply", minutes=30, heartbeat=5)
            await execute("payment_recovery_publish", minutes=5)
        except BaseException as exc:
            if not self._stopped:
                await execute("payment_recovery_failure", failure_input(run_id, exc), minutes=2)
                raise


@workflow.defn(name=PAID_ADS_MONITOR_WORKFLOW_NAME)
class PaidAdsMonitorWorkflow:
    """Read, decide, apply the bounded automatic changes, save proposals, publish. The run
    never waits for a person; proposals are approved outside it."""

    def __init__(self) -> None:
        self._stopped = False

    @workflow.signal(name="stop")
    async def stop(self) -> None:
        self._stopped = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def execute(name, argument=run_id, *, minutes, heartbeat=None):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=heartbeat) if heartbeat else None,
                retry_policy=RetryPolicy(
                    maximum_attempts=3, maximum_interval=timedelta(seconds=10)
                ),
            )

        try:
            for name, minutes, heartbeat in (
                ("paid_ads_monitor_prepare", 5, None),
                ("paid_ads_monitor_read", 10, 3),
                ("paid_ads_monitor_decide", 10, 4),
                ("paid_ads_monitor_apply", 10, 3),
                ("paid_ads_monitor_propose", 5, None),
                ("paid_ads_monitor_publish", 10, 4),
            ):
                if self._stopped:
                    return
                await execute(name, minutes=minutes, heartbeat=heartbeat)
        except BaseException as exc:
            if not self._stopped:
                await execute("paid_ads_monitor_failure", failure_input(run_id, exc), minutes=2)
                raise


@workflow.defn(name="organic.keyword_plan")
class KeywordPlanWorkflow:
    def __init__(self) -> None:
        self._stopped = False

    @workflow.signal(name="stop")
    async def stop(self) -> None:
        self._stopped = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def execute(name, argument=run_id, *, minutes=5):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                retry_policy=RetryPolicy(
                    maximum_attempts=3, maximum_interval=timedelta(seconds=10)
                ),
            )

        try:
            for name in ("keyword_prepare", "keyword_collect"):
                if self._stopped:
                    return
                # Screening may wait ten minutes a call: v9 runs up to four rounds of
                # batches, each with one retry, after research.
                await execute(name, minutes=90 if name == "keyword_collect" else 5)
            count = await execute("keyword_sample_count")
            if workflow.patched("keyword-inspect-batch-v1"):
                # One activity inspects the samples a few at a time. Each sample keeps its own
                # receipt; a stop is fenced by the run's status before every paid request.
                if count and not self._stopped:
                    await workflow.execute_activity(
                        "keyword_inspect_batch",
                        run_id,
                        start_to_close_timeout=timedelta(minutes=20),
                        heartbeat_timeout=timedelta(minutes=2),
                        retry_policy=RetryPolicy(
                            maximum_attempts=3, maximum_interval=timedelta(seconds=10)
                        ),
                    )
            else:
                # Histories started before the batch keep inspecting one sample per activity.
                for index in range(count):
                    if self._stopped:
                        return
                    await execute("keyword_inspect", {"run_id": run_id, "index": index}, minutes=2)
            for name in ("keyword_review", "keyword_publish", "keyword_project"):
                if self._stopped:
                    return
                # The review's model call may wait seven minutes; the activity must outlast it.
                await execute(name, minutes=10 if name == "keyword_review" else 5)
        except BaseException as exc:
            if not self._stopped:
                await execute("keyword_failure", failure_input(run_id, exc))
                raise


@workflow.defn(name=PAID_ADS_ASSESSMENT_WORKFLOW_NAME)
class PaidAdsAssessmentWorkflow:
    """Prepare, gather, research, assess, publish, project. Only the run identifier enters
    history; activities hold every receipted result. A stop fences new paid work."""

    def __init__(self) -> None:
        self._stopped = False

    @workflow.signal(name="stop")
    async def stop(self) -> None:
        self._stopped = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def execute(name, argument=run_id, *, minutes, heartbeat=None):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=heartbeat) if heartbeat else None,
                retry_policy=RetryPolicy(
                    maximum_attempts=3, maximum_interval=timedelta(seconds=10)
                ),
            )

        try:
            for name, minutes, heartbeat in (
                ("paid_ads_prepare", 5, None),
                ("paid_ads_gather", 10, 3),
                ("paid_ads_research", 25, 4),
                ("paid_ads_assess", 20, 6),
                ("paid_ads_publish", 5, None),
                ("paid_ads_project", 2, None),
            ):
                if self._stopped:
                    return
                await execute(name, minutes=minutes, heartbeat=heartbeat)
        except BaseException as exc:
            if not self._stopped:
                await execute("paid_ads_failure", failure_input(run_id, exc), minutes=1)
                raise


@workflow.defn(name="content.plan")
class ContentPlanWorkflow:
    def __init__(self) -> None:
        self._stopped = False
        self._approved = False

    @workflow.signal(name="stop")
    async def stop(self) -> None:
        self._stopped = True

    @workflow.signal(name="approve")
    async def approve(self) -> None:
        self._approved = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            if workflow.patched("content-plan-agent-v1"):
                # v9 (content-editorial-v9): Tin reads the pages and publishes the brief, then
                # the planning agent runs as a child; older contracts answer {} and go on.
                child = await workflow.execute_activity(
                    "content_plan_research",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=15),
                    retry_policy=RetryPolicy(
                        maximum_attempts=3, maximum_interval=timedelta(seconds=10)
                    ),
                )
                if (child or {}).get("temporal_workflow_id"):
                    # The agent's own run records why it stopped; the plan names it.
                    with contextlib.suppress(Exception):
                        await workflow.execute_child_workflow(
                            child["executor"],
                            child["run_id"],
                            id=child["temporal_workflow_id"],
                            task_queue=workflow.info().task_queue,
                            parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                            cancellation_type=workflow.ChildWorkflowCancellationType.ABANDON,
                        )
            # Up to 60 page reads (four at a time, 20 s each) and a model wait of five and a
            # half minutes must fit in one attempt; a cut-off model call cannot be bought again.
            published = await workflow.execute_activity(
                "content_plan_execute",
                run_id,
                start_to_close_timeout=timedelta(minutes=15),
                retry_policy=RetryPolicy(
                    maximum_attempts=3, maximum_interval=timedelta(seconds=10)
                ),
            )
            if workflow.patched("content-plan-approval-v1") and (published or {}).get("review"):
                # v10: a program's first plan waits in Decisions, with no timer, until the
                # founder approves it; a decline ends the run through the review dispatcher.
                await workflow.wait_condition(lambda: self._approved or self._stopped)
                if self._stopped:
                    return
                await workflow.execute_activity(
                    "content_plan_approved",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=1),
                    retry_policy=RetryPolicy(maximum_attempts=5),
                )
        except BaseException as exc:
            if self._stopped:
                return
            await workflow.execute_activity(
                "content_plan_failure",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name="organic.traffic_system")
class OrganicTrafficSystemWorkflow:
    """Fixed composition; only run identifiers and finite step names enter history."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument, minutes=2):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )

        async def step(name):
            payload = {"run_id": run_id, "step": name}
            try:
                child = await call("organic_system_step", payload)
                if "run_id" in child:
                    await workflow.execute_child_workflow(
                        child["executor"],
                        child["run_id"],
                        id=child["temporal_workflow_id"],
                        task_queue=workflow.info().task_queue,
                        parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                        cancellation_type=workflow.ChildWorkflowCancellationType.ABANDON,
                    )
            except Exception:
                await call("organic_system_step_failure", payload)
            await call("organic_system_progress", run_id)

        async def weekly_articles():
            try:
                await call("organic_system_weekly_articles", run_id)
            except Exception:
                await call("organic_system_weekly_articles_failure", run_id)

        async def page_refresh(child):
            try:
                await workflow.execute_child_workflow(
                    child["executor"],
                    child["run_id"],
                    id=child["temporal_workflow_id"],
                    task_queue=workflow.info().task_queue,
                    parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                    cancellation_type=workflow.ChildWorkflowCancellationType.ABANDON,
                )
            except Exception:
                # A refresh never fails the recipe; its own run records why it stopped.
                return

        async def measure(name):
            try:
                child = await call("organic_system_measurement", {"run_id": run_id, "step": name})
                if child.get("temporal_workflow_id"):
                    await workflow.execute_child_workflow(
                        child["executor"],
                        child["run_id"],
                        id=child["temporal_workflow_id"],
                        task_queue=workflow.info().task_queue,
                        parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                        cancellation_type=workflow.ChildWorkflowCancellationType.ABANDON,
                    )
            except Exception:
                # A measurement never fails the recipe; its receipt or run records why.
                return

        async def measurement():
            # v7: the traffic snapshot, then Page decisions, which reads it. A pinned v6 or
            # earlier recipe answers skipped and starts nothing.
            for name in ("snapshot", "decisions"):
                await measure(name)

        try:
            await call("organic_system_prepare", run_id)
            audit = asyncio.create_task(step("audit"))
            keywords = asyncio.create_task(step("keywords"))
            await audit
            technical = asyncio.create_task(step("technical"))
            measured = None
            if workflow.patched("organic-measurement-v1"):
                # After the audit, whose summary both read, and before the content plan, which
                # reads the snapshot and the decisions.
                measured = asyncio.create_task(measurement())
            await keywords
            if measured is not None:
                await measured
            await step("content")
            await technical
            if workflow.patched("organic-content-continuation-v1"):
                weekly = None
                if workflow.patched("organic-weekly-articles-v1"):
                    # Saved beside the first draft, which may wait days for review. A failure
                    # is recorded on its own and never fails the recipe's child runs.
                    weekly = asyncio.create_task(weekly_articles())
                refresh = None
                if workflow.patched("organic-refresh-child-v1"):
                    # The first page refresh is prepared before the draft and runs as a child
                    # beside it. The system waits for it, so its budget never settles while
                    # the refresh still spends.
                    try:
                        child = await call("organic_system_refresh", run_id)
                    except Exception:
                        child = {}
                    if (child or {}).get("temporal_workflow_id"):
                        refresh = asyncio.create_task(page_refresh(child))
                await step("draft")
                await step("delivery")
                if weekly is not None:
                    await weekly
                if refresh is not None:
                    await refresh
            succeeded = await call("organic_system_finish", run_id, minutes=5)
            if not succeeded:
                raise ApplicationError("One or more organic system steps could not finish.")
        except BaseException as exc:
            await call("organic_system_failure", failure_input(run_id, exc))
            raise


# Style capture, X style and X revise make one model call that may wait up to the provider's
# 600-second default for a 32,000-token answer; X style also reads up to three timeline pages
# first. Activity options are not workflow commands, so this changes no history.
MODEL_STEP_TIMEOUT = timedelta(minutes=15)


@workflow.defn(name="style.capture")
class StyleCaptureWorkflow:
    def __init__(self) -> None:
        self._approved = False

    @workflow.signal(name="approve")
    async def approve(self) -> None:
        self._approved = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            for step in ("style_prepare", "style_extract"):
                await workflow.execute_activity(
                    step,
                    run_id,
                    start_to_close_timeout=MODEL_STEP_TIMEOUT
                    if step == "style_extract"
                    else timedelta(minutes=5),
                    retry_policy=RetryPolicy(maximum_attempts=3),
                )
            if workflow.patched("style-capture-review-v1"):
                # The guide is proposed for review; the active guide changes only on approval.
                review_required = await workflow.execute_activity(
                    "style_propose",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=5),
                    retry_policy=RetryPolicy(maximum_attempts=5),
                )
                if review_required:
                    await workflow.wait_condition(lambda: self._approved)
                    await workflow.execute_activity(
                        "style_record_approval",
                        run_id,
                        start_to_close_timeout=timedelta(minutes=1),
                        retry_policy=RetryPolicy(maximum_attempts=5),
                    )
            await workflow.execute_activity(
                "style_publish",
                run_id,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "style_failure",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name="social.x_draft")
class XDraftWorkflow:
    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, payload):
            return await workflow.execute_activity(
                name,
                payload,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )

        try:
            await call("x_draft_prepare", run_id)
            for step in ("style", "compose"):
                child = await call("x_draft_step", {"run_id": run_id, "step": step})
                if child.get("run_id"):
                    # A voice child waits durably on its existing approval signal.
                    # The parent cannot dispatch composition until that child succeeds.
                    await workflow.execute_child_workflow(
                        child["executor"],
                        child["run_id"],
                        id=child["temporal_workflow_id"],
                        task_queue=workflow.info().task_queue,
                        parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                        cancellation_type=workflow.ChildWorkflowCancellationType.ABANDON,
                    )
            await call("x_draft_finish", run_id)
        except BaseException as exc:
            await call("x_draft_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name="social.x_revise")
class XFeedbackWorkflow:
    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=MODEL_STEP_TIMEOUT
                if name == "x_feedback_generate"
                else timedelta(minutes=5),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )

        try:
            await call("x_feedback_generate")
            await call("x_feedback_publish")
        except BaseException as exc:
            await call("x_feedback_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name="social.x_style")
class XStyleWorkflow:
    def __init__(self) -> None:
        self._approved = False

    @workflow.signal(name="approve")
    async def approve(self) -> None:
        self._approved = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=MODEL_STEP_TIMEOUT
                if name == "x_style_extract"
                else timedelta(minutes=5),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )

        try:
            await call("x_style_prepare")
            await call("x_style_extract")
            if await call("x_style_propose"):
                await workflow.wait_condition(lambda: self._approved)
                await call("x_style_record_approval")
            await call("x_style_publish")
        except BaseException as exc:
            await call("x_style_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name="social.x_publish")
class XPublishWorkflow:
    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            await workflow.execute_activity(
                "x_publish_execute",
                run_id,
                start_to_close_timeout=timedelta(minutes=15),
                heartbeat_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "x_publish_failure",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


LINKEDIN_LISTEN_PATCH = "linkedin-listen-v1"


@workflow.defn(name="social.linkedin_publish")
class LinkedInPublishWorkflow:
    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            await workflow.execute_activity(
                "linkedin_publish_execute",
                run_id,
                start_to_close_timeout=timedelta(minutes=15),
                heartbeat_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "linkedin_publish_failure",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise
        if not workflow.patched(LINKEDIN_LISTEN_PATCH):
            return
        # The post is out. Listening to it never changes how publishing ended; a post whose
        # listening doesn't start is read by the daily results run instead.
        try:
            child = await workflow.execute_activity(
                "linkedin_listen_start",
                run_id,
                start_to_close_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            if child:
                await workflow.start_child_workflow(
                    child["executor"],
                    child["run_id"],
                    id=child["temporal_workflow_id"],
                    task_queue=workflow.info().task_queue,
                    parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                    cancellation_type=workflow.ChildWorkflowCancellationType.ABANDON,
                )
        except (ActivityError, WorkflowAlreadyStartedError):
            workflow.logger.warning("LinkedIn listening did not start for run %s", run_id)


@workflow.defn(name="social.linkedin_post_slots")
class LinkedInPostSlotsWorkflow:
    """Posting slots never run as themselves: when a slot comes, the scheduled dispatcher
    starts the publish run for the queue's next post (linkedin_slots.dispatch_slot), and Tin
    refuses to start a slot by hand. The executor is registered so the catalog entry has one."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        raise ApplicationError(
            "Posting slots post through the LinkedIn publish run; nothing was posted.",
            non_retryable=True,
        )


@workflow.defn(name=LINKEDIN_LISTEN_WORKFLOW_NAME)
class LinkedInListenWorkflow:
    """Read one post Tin published at fixed times after posting. Timers hold no worker; only
    the run ID, a checkpoint name, the post's publish time and each outcome enter history."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )

        try:
            prepared = await call("linkedin_listen_prepare")
            published = datetime.fromisoformat(prepared["published_at"])
            for checkpoint, hours in LINKEDIN_LISTEN_CHECKPOINTS:
                wait = published + timedelta(hours=hours) - workflow.now()
                if wait > timedelta(0):
                    await workflow.sleep(wait)
                # An unanswered reading is retried for a while, then skipped by the activity.
                outcome = await workflow.execute_activity(
                    "linkedin_listen_read",
                    {"run_id": run_id, "checkpoint": checkpoint},
                    start_to_close_timeout=timedelta(minutes=5),
                    retry_policy=RetryPolicy(
                        initial_interval=timedelta(minutes=1),
                        maximum_interval=timedelta(minutes=10),
                        maximum_attempts=LINKEDIN_LISTEN_READ_ATTEMPTS,
                        non_retryable_error_types=["IntegrationAuthorizationError"],
                    ),
                )
                if outcome == "removed":
                    break
            await call("linkedin_listen_finish")
        except BaseException as exc:
            await call("linkedin_listen_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name=LINKEDIN_RESULTS_WORKFLOW_NAME)
class LinkedInResultsWorkflow:
    """Read the window's posts and follower counts, then rewrite the results files."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5, heartbeat=None):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=heartbeat) if heartbeat else None,
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(minutes=1),
                    maximum_attempts=3,
                    non_retryable_error_types=["IntegrationAuthorizationError"],
                ),
            )

        try:
            await call("linkedin_results_prepare")
            await call("linkedin_results_read", minutes=20, heartbeat=3)
            await call("linkedin_results_publish")
        except BaseException as exc:
            await call("linkedin_results_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name=LINKEDIN_ENGAGERS_WORKFLOW_NAME)
class LinkedInEngagersWorkflow:
    """Read the founder's own posts and the company page's, then who reacted to and commented on
    each, a few pages at a time; score
    the people against the ICP file and write the list. History holds post URNs, page
    offsets and counts; names, headlines and scores stay in Postgres."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=2) if minutes > 5 else None,
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=3,
                    non_retryable_error_types=[
                        "IntegrationAuthorizationError",
                        "WorkflowInputError",
                        "BillingError",
                    ],
                ),
            )

        try:
            await call("linkedin_engagers_prepare")
            posts = await call("linkedin_engagers_posts", minutes=8)
            notes = {"posts": len(posts), "reactions": 0, "unread": 0, "capped": False}
            reads = ("reactions",)
            if workflow.patched("linkedin-comments-v1"):
                reads = ("reactions", "comments")
                notes["comments"] = 0
                company = await call("linkedin_engagers_company_posts", minutes=8)
                if company["outcome"] == "stopped":
                    notes["stopped"] = company["reason"]
                elif company["outcome"] == "unread":
                    notes["page_unread"] = company["reason"]
                # A member's repost of the page's post is theirs; the same post is read once.
                known = {post["thread_urn"] for post in posts}
                added = [post for post in company["posts"] if post["thread_urn"] not in known]
                posts = [*posts, *added]
                notes["posts"] = len(posts)
                notes["page_posts"] = len(added)
            for post in posts:
                unread = False
                for what in reads:
                    # A post LinkedIn counts no comments on takes no read of them.
                    if notes.get("stopped") or (what == "comments" and post["comments"] == 0):
                        continue
                    start = 0
                    while start is not None:
                        page = await call(
                            f"linkedin_engagers_{what}",
                            {"run_id": run_id, **post, "start": start},
                            minutes=8,
                        )
                        notes[what] += page["people"]
                        notes["capped"] = notes["capped"] or page["capped"]
                        start = page["next_start"]
                        unread = unread or page["outcome"] == "unread"
                        if page["outcome"] == "stopped":
                            notes["stopped"] = page["reason"]
                            break
                notes["unread"] += unread
                if notes.get("stopped"):
                    break
            await call("linkedin_engagers_score", minutes=20)
            if not notes.get("stopped") and workflow.patched("linkedin-accepted-v1"):
                # Who accepted the member's connection requests, about once a day.
                accepted = await call("linkedin_engagers_accepted", minutes=8)
                notes["accepted"] = accepted["accepted"]
            await call("linkedin_engagers_publish", {"run_id": run_id, "notes": notes})
        except BaseException as exc:
            await call("linkedin_engagers_failure", failure_input(run_id, exc))
            raise


# Reads of withdrawals per run, a dozen requests each: the day's most (linkedin_withdrawals)
# is reached first.
WITHDRAW_READS = 3


async def _withdraw_old_requests(run_id: str) -> None:
    """Take back the member's connection requests nobody answered in three weeks, a few at a
    time. One try each, and never in the way of the run: what is left waits for another day."""

    for read in range(WITHDRAW_READS):
        try:
            done = await workflow.execute_activity(
                "linkedin_requests_withdraw",
                {"run_id": run_id, "read": read},
                start_to_close_timeout=timedelta(minutes=8),
                retry_policy=RetryPolicy(maximum_attempts=1),
            )
        except ActivityError as error:
            if is_cancelled_exception(error):
                raise
            return
        if not done["more"]:
            return


@workflow.defn(name=LINKEDIN_PROFILE_VIEWERS_WORKFLOW_NAME)
class LinkedInProfileViewersWorkflow:
    """Read who viewed the founder's profile, newest first, up to ten pages at a time, until a
    read adds nobody new; score the people against the ICP file, look up the profile IDs of
    those who fit, and write the list. History holds read numbers and counts; names, headlines,
    scores and LinkedIn's request for the next page stay in Postgres."""

    # Reads per run (linkedin_profile_viewers.MAX_READS), each up to ten pages of ten viewers.
    reads = 3

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=2) if minutes > 5 else None,
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=3,
                    non_retryable_error_types=[
                        "IntegrationAuthorizationError",
                        "WorkflowInputError",
                        "BillingError",
                    ],
                ),
            )

        try:
            await call("linkedin_viewers_prepare")
            notes = {"viewers": 0, "new": 0, "anonymous": 0}
            for index in range(self.reads):
                read = await call(
                    "linkedin_viewers_read", {"run_id": run_id, "read": index}, minutes=8
                )
                notes["viewers"] += read["people"] or 0
                notes["new"] += read["new"] or 0
                notes["anonymous"] += read["anonymous"] or 0
                if read.get("total_views") is not None:
                    notes.setdefault("total_views", read["total_views"])
                if read.get("reason") == "viewers_format_changed":
                    notes["format_changed"] = True
                if read["outcome"] == "stopped":
                    notes["stopped"] = read["reason"]
                    break
                if read["outcome"] != "read":
                    notes["unread"] = read["reason"]
                    break
                # Everything on these pages was already in People: the rest is older.
                if not read["more"] or not read["new"]:
                    break
            await call("linkedin_viewers_score", minutes=20)
            if not notes.get("stopped"):
                found = await call("linkedin_viewers_ids", minutes=8)
                notes["looked_up"] = found["looked_up"]
                if workflow.patched("linkedin-accepted-v1"):
                    # Who accepted the member's connection requests, about once a day.
                    accepted = await call("linkedin_viewers_accepted", minutes=8)
                    notes["accepted"] = accepted["accepted"]
                if workflow.patched("linkedin-withdraw-v1"):
                    await _withdraw_old_requests(run_id)
            await call("linkedin_viewers_publish", {"run_id": run_id, "notes": notes})
        except BaseException as exc:
            await call("linkedin_viewers_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name=LINKEDIN_CAMPAIGN_WORKFLOW_NAME)
class LinkedInCampaignWorkflow:
    """A sender's LinkedIn campaigns, once a day: every active campaign row whose sender is
    the run's account. It reads the leads' site visits again, puts leads into campaigns, queues
    the connection requests due (the sender's own sending run sends them), reads who accepted
    and who replied, hands over or closes whoever replied, writes the messages due and sends
    them one at a time, then writes the numbers. Each send step asks an activity what comes
    next, so every decision about time is made from Postgres. History holds counts, message
    IDs, waits and Tin's own sentences; names, reasons and words stay in Postgres and Files.

    Until 2.0.0 a run was one People tag's campaign: requests, accepts, replies and a report.
    A run whose first activity answered nothing is one of those still open, and finishes the
    way it started."""

    # Inbox reads per run: conversation pages five at a time, then the campaign people's
    # threads a batch at a time. Runaway guards well above a day of a campaign's replies.
    conversation_reads = 3
    message_reads = 5

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=2) if minutes > 5 else None,
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=3,
                    non_retryable_error_types=[
                        "IntegrationAuthorizationError",
                        "WorkflowInputError",
                        "BillingError",
                    ],
                ),
            )

        try:
            prepared = await call("linkedin_campaign_prepare")
            # The marker, not the answer alone, picks the row walk: a worker of the release
            # before this one may take a task of a run this release started.
            if workflow.patched("linkedin-campaign-rows") and isinstance(prepared, dict):
                await self._rows(call, run_id, prepared)
                return
            queued = await call("linkedin_campaign_top_up")
            accepted = await call("linkedin_campaign_accepted", minutes=8)
            notes = {
                "queued": queued["queued"],
                "refused": queued.get("refused"),
                "accepted": accepted.get("accepted", 0),
            }
            if workflow.patched("linkedin-campaign-replies"):
                unread = await self._replies(call, run_id, "linkedin_campaign")
                if unread:
                    notes["inbox_unread"] = unread
            await call("linkedin_campaign_publish", {"run_id": run_id, "notes": notes})
        except BaseException as exc:
            await call("linkedin_campaign_failure", failure_input(run_id, exc))
            raise

    async def _rows(self, call, run_id: str, prepared: dict) -> None:
        """The run over the sender's campaign rows."""

        await self._engagement(prepared["project_id"])
        enrolled = await call("campaigns_enroll", minutes=8)
        queued = await call("campaigns_top_up")
        accepted = await call("campaigns_accepted", minutes=8)
        if workflow.patched("linkedin-withdraw-v1"):
            await _withdraw_old_requests(run_id)
        notes = {
            "campaigns": enrolled["campaigns"],
            "enrolled": enrolled["enrolled"],
            "passed": enrolled["passed"],
            "moved": enrolled.get("moved", 0),
            "queued": queued["queued"],
            "refused": queued.get("refused"),
            "slow": queued.get("slow"),
            "accepted": accepted.get("accepted", 0),
        }
        unread = await self._replies(call, run_id, "campaigns", whole=True)
        if unread:
            notes["inbox_unread"] = unread
        replies = await call("campaigns_replies", minutes=20)
        notes["replies"] = replies["replies"]
        drafted = await call(
            "campaigns_draft", {"run_id": run_id, "inbox_read": not unread}, minutes=25
        )
        notes["held"] = drafted["held"]
        notes["skipped"] = drafted["skipped"]
        for _ in range(CAMPAIGNS_SEND_STEPS):
            step = await call("campaigns_next")
            if step["action"] == "done":
                break
            if step["action"] == "wait":
                await workflow.sleep(timedelta(seconds=step["seconds"]))
            elif step["action"] == "send":
                sent = await call(
                    "campaigns_send",
                    {"run_id": run_id, "message_id": step["message_id"]},
                    minutes=6,
                )
                if sent.get("outcome") == "wait":
                    wait = sent.get("wait") or 60
                    if wait > CAMPAIGNS_LONGEST_WAIT:
                        # Hours away (the session is out, LinkedIn is down): the run ends and
                        # tomorrow's writes what is left, or the sender gets no run for days.
                        break
                    await workflow.sleep(timedelta(seconds=wait))
                elif sent.get("outcome") == "paused":
                    break
        await call("campaigns_publish", {"run_id": run_id, "notes": notes})

    async def _engagement(self, project_id: str) -> None:
        """Read the project's open leads' site visits again, so whoever came back since
        yesterday is placed with today's engagement. It is one try: a PostHog that is away
        or not connected never holds the day's sending."""

        try:
            await workflow.execute_activity(
                "people_engagement_refresh",
                {"project_id": project_id},
                start_to_close_timeout=timedelta(minutes=10),
                heartbeat_timeout=timedelta(minutes=2),
                retry_policy=RetryPolicy(maximum_attempts=1),
            )
        except ActivityError:
            pass

    async def _replies(self, call, run_id: str, prefix: str, *, whole: bool = False) -> str | None:
        """Read the inbox for the campaigns' replies; the reason a read stopped, if one did.
        With `whole`, an inbox with more to read than a run's reads is unread too, so no
        follow-up goes to someone whose thread wasn't reached."""

        left = "more to read than one run reads" if whole else None

        for index in range(self.conversation_reads):
            read = await call(
                f"{prefix}_conversations", {"run_id": run_id, "read": index}, minutes=8
            )
            if read["outcome"] == "nothing":
                return None
            if read["outcome"] != "read":
                return read.get("reason") or read["outcome"]
            if not read["more"]:
                break
        else:
            if left:
                return left
        for index in range(self.message_reads):
            read = await call(f"{prefix}_messages", {"run_id": run_id, "read": index}, minutes=8)
            if read["outcome"] != "read":
                return read.get("reason") or read["outcome"]
            if not read["more"]:
                break
        else:
            return left
        return None


@workflow.defn(name=LINKEDIN_CONNECTIONS_WORKFLOW_NAME)
class LinkedInConnectionsWorkflow:
    """Read the founder's own LinkedIn connections, newest first, ten pages at a time to the
    end of the list, or, once it was read to the end, to the connections Tin already has; then
    read the current company and position of up to a hundred of them, never-read first; and
    write the list. History holds read numbers and counts; names,
    positions and where the next read starts stay in Postgres."""

    # Reads per run (linkedin_connections_export.LIST_READS and POSITION_READS).
    list_reads = 20
    position_reads = 5

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=2) if minutes > 5 else None,
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=3,
                    non_retryable_error_types=[
                        "IntegrationAuthorizationError",
                        "WorkflowInputError",
                        "BillingError",
                    ],
                ),
            )

        try:
            await call("linkedin_connections_prepare")
            notes = {"people": 0, "new": 0, "unnamed": 0, "positions": 0, "placed": 0}
            for index in range(self.list_reads):
                read = await call(
                    "linkedin_connections_read", {"run_id": run_id, "read": index}, minutes=8
                )
                notes["people"] += read["people"] or 0
                notes["new"] += read["new"] or 0
                notes["unnamed"] += read["unnamed"] or 0
                # New connections since the list's baseline, and whether the run stopped at
                # connections it already had. Reads from before don't say.
                if read.get("joined"):
                    notes["joined"] = notes.get("joined", 0) + read["joined"]
                if read.get("caught_up"):
                    notes["caught_up"] = True
                if read["outcome"] == "stopped":
                    notes["stopped"] = read["reason"]
                    break
                if read["outcome"] != "read":
                    notes["unread"] = read["reason"]
                    break
                if not read["more"]:
                    break
            else:
                notes["capped"] = True
            if not notes.get("stopped"):
                for index in range(self.position_reads):
                    read = await call(
                        "linkedin_connections_positions",
                        {"run_id": run_id, "read": index},
                        minutes=8,
                    )
                    notes["positions"] += read["read"] or 0
                    notes["placed"] += read["found"] or 0
                    if read["outcome"] == "stopped":
                        notes["stopped"] = read["reason"]
                        break
                    if read["outcome"] != "read" or not read["more"]:
                        break
            await call("linkedin_connections_publish", {"run_id": run_id, "notes": notes})
        except BaseException as exc:
            await call("linkedin_connections_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name=LINKEDIN_FEED_WORKFLOW_NAME)
class LinkedInFeedWorkflow:
    """Read the member's LinkedIn home feed, three pages at a time, up to the run's pages; then
    the first comments and reactors of the posts Tin hasn't read before; and write the posts to
    Files. History holds read numbers and counts; posts and where the next read starts stay in
    Postgres."""

    # Reads per run (linkedin_feed_store.FEED_READS and DETAIL_READS).
    feed_reads = 10
    detail_reads = 25

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=2) if minutes > 5 else None,
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=3,
                    non_retryable_error_types=[
                        "IntegrationAuthorizationError",
                        "WorkflowInputError",
                        "BillingError",
                    ],
                ),
            )

        try:
            await call("linkedin_feed_prepare")
            notes = {"posts": 0, "new": 0, "skipped": 0, "detailed": 0}
            for index in range(self.feed_reads):
                read = await call(
                    "linkedin_feed_read", {"run_id": run_id, "read": index}, minutes=8
                )
                notes["posts"] += read["posts"] or 0
                notes["new"] += read["new"] or 0
                notes["skipped"] += read["skipped"] or 0
                if read["outcome"] == "stopped":
                    notes["stopped"] = read["reason"]
                    break
                if read["outcome"] != "read":
                    notes["unread"] = read["reason"]
                    break
                if not read["more"]:
                    break
            if not notes.get("stopped"):
                for index in range(self.detail_reads):
                    read = await call(
                        "linkedin_feed_details", {"run_id": run_id, "read": index}, minutes=8
                    )
                    notes["detailed"] += read["detailed"] or 0
                    notes["failed"] = notes.get("failed", 0) + (read.get("failed") or 0)
                    if read["outcome"] == "stopped":
                        notes["stopped"] = read["reason"]
                        break
                    if read["outcome"] != "read" or not read["more"]:
                        break
            await call("linkedin_feed_publish", {"run_id": run_id, "notes": notes})
        except BaseException as exc:
            await call("linkedin_feed_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name=LINKEDIN_INBOX_WORKFLOW_NAME)
class LinkedInInboxWorkflow:
    """Read the member's LinkedIn inbox conversations active within the run's window (default
    14 days), fetch messages for new or updated conversations, keep them in Postgres, and write
    the window's conversations and messages to Files. History holds only read numbers, counts
    and the pinned window start."""

    # Reads per run (linkedin_inbox_store.CONVERSATION_READS and MESSAGE_READS).
    conversation_reads = 4
    message_reads = 20

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=2) if minutes > 5 else None,
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=3,
                    non_retryable_error_types=[
                        "IntegrationAuthorizationError",
                        "WorkflowInputError",
                        "BillingError",
                    ],
                ),
            )

        try:
            window = await call("linkedin_inbox_prepare")
            days, since = window["days"], window["since"]
            notes = {
                "conversations": 0,
                "new": 0,
                "skipped": 0,
                "synced": 0,
                "failed": 0,
                "messages": 0,
            }
            for index in range(self.conversation_reads):
                read = await call(
                    "linkedin_inbox_conversations",
                    {"run_id": run_id, "read": index, "since": since},
                    minutes=8,
                )
                notes["conversations"] += read["conversations"] or 0
                notes["new"] += read["new"] or 0
                notes["skipped"] += read["skipped"] or 0
                if read["outcome"] == "stopped":
                    notes["stopped"] = read["reason"]
                    break
                if read["outcome"] != "read":
                    notes["unread"] = read["reason"]
                    break
                if not read["more"]:
                    break
            if not notes.get("stopped"):
                for index in range(self.message_reads):
                    read = await call(
                        "linkedin_inbox_messages",
                        {"run_id": run_id, "read": index, "since": since},
                        minutes=8,
                    )
                    notes["synced"] += read["synced"] or 0
                    notes["failed"] += read["failed"] or 0
                    notes["messages"] += read["messages"] or 0
                    if read["outcome"] == "stopped":
                        notes["stopped"] = read["reason"]
                        break
                    if read["outcome"] != "read" or not read["more"]:
                        break
            await call(
                "linkedin_inbox_publish",
                {"run_id": run_id, "notes": notes, "days": days, "since": since},
            )
        except BaseException as exc:
            await call("linkedin_inbox_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name=LINKEDIN_REQUESTS_WORKFLOW_NAME)
class LinkedInRequestsWorkflow:
    """Send a member's queued connection requests one at a time, and finish once nothing is
    left to send; the member's LinkedIn reads then read who accepted. The run sends every batch
    queued while it still has requests waiting. Each step asks an activity what comes next,
    so every decision about time is made from Postgres; history holds request IDs, waits and
    outcomes. Runs from before still follow a "check" step."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=3,
                    non_retryable_error_types=[
                        "IntegrationAuthorizationError",
                        "WorkflowInputError",
                        "BillingError",
                    ],
                ),
            )

        try:
            await call("linkedin_requests_prepare")
            for _ in range(LINKEDIN_REQUESTS_STEPS):
                step = await call("linkedin_requests_next")
                if step["action"] == "done":
                    break
                if step["action"] == "wait":
                    await workflow.sleep(timedelta(seconds=step["seconds"]))
                elif step["action"] == "send":
                    sent = await call(
                        "linkedin_requests_send",
                        {"run_id": run_id, "request_id": step["request_id"]},
                        minutes=6,
                    )
                    if sent.get("outcome") == "wait":
                        await workflow.sleep(timedelta(seconds=sent.get("wait") or 60))
                elif step["action"] == "check":
                    await call("linkedin_requests_check", minutes=8)
            else:
                if workflow.patched("linkedin-requests-one-line-v1"):
                    # A member's line can outlast the steps: carry on as the same run rather
                    # than finish with requests waiting. Preparation is safe to repeat.
                    workflow.continue_as_new(run_id)
            await call("linkedin_requests_finish")
        except workflow.ContinueAsNewError:
            raise
        except BaseException as exc:
            await call("linkedin_requests_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name=LINKEDIN_MESSAGES_WORKFLOW_NAME)
class LinkedInMessagesWorkflow:
    """Send a member's message to each person they named, one at a time from the account's
    saved session, and finish once nothing is left to send. Each step asks an activity what
    comes next, so every decision about time is made from Postgres; history holds message IDs,
    waits and outcomes, never names or the message's words."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=3,
                    non_retryable_error_types=[
                        "IntegrationAuthorizationError",
                        "WorkflowInputError",
                        "BillingError",
                    ],
                ),
            )

        try:
            await call("linkedin_messages_prepare")
            for _ in range(LINKEDIN_MESSAGES_STEPS):
                step = await call("linkedin_messages_next")
                if step["action"] == "done":
                    break
                if step["action"] == "wait":
                    await workflow.sleep(timedelta(seconds=step["seconds"]))
                elif step["action"] == "send":
                    sent = await call(
                        "linkedin_messages_send",
                        {"run_id": run_id, "message_id": step["message_id"]},
                        minutes=6,
                    )
                    if sent.get("outcome") == "wait":
                        await workflow.sleep(timedelta(seconds=sent.get("wait") or 60))
            await call("linkedin_messages_finish")
        except BaseException as exc:
            await call("linkedin_messages_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name=PEOPLE_RATE_WORKFLOW_NAME)
class PeopleRateWorkflow:
    """Rate everyone in People who did something and has no current rating, then list them.
    History holds the run ID and counts; names and ratings stay in Postgres."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        policy = RetryPolicy(initial_interval=timedelta(seconds=30), maximum_attempts=3)
        try:

            async def score() -> dict:
                # One round: up to people_icp.SCORE_SECONDS of rating, then the count of who
                # is left.
                return await workflow.execute_activity(
                    "people_rate_score",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=25),
                    heartbeat_timeout=timedelta(minutes=2),
                    retry_policy=policy,
                )

            counts = await score()
            if workflow.patched("people-rate-rounds-v1"):
                # Round after round until nobody is left, a round settles nobody (the model
                # failing for everyone it tried), or the project's daily guard holds it.
                rated = counts["rated"]
                while counts["left"] and counts.get("settled") and not counts["held"]:
                    counts = await score()
                    rated += counts["rated"]
                counts = {**counts, "rated": rated}
            if not workflow.patched("people-rate-no-phones-v1") and workflow.patched(
                "people-rate-phones-v1"
            ):
                # Runs from when this workflow bought phone numbers replay the step; the activity
                # looks nobody up any more.
                found = 0
                while True:
                    phones = await workflow.execute_activity(
                        "people_rate_phones",
                        run_id,
                        start_to_close_timeout=timedelta(minutes=20),
                        heartbeat_timeout=timedelta(minutes=2),
                        retry_policy=policy,
                    )
                    found += phones["found"]
                    if not (phones["left"] and phones["looked_up"]) or phones["held"]:
                        break
                counts = {**counts, "phones": found}
            await workflow.execute_activity(
                "people_rate_publish",
                {"run_id": run_id, **counts},
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=policy,
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "people_rate_failure",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=policy,
            )
            raise


@workflow.defn(name=MEETING_TASKS_WORKFLOW_NAME)
class MeetingTasksWorkflow:
    """File Work items from one call Tin filed (meeting_tasks.py): one model call, then the
    board writes. History holds the run ID and counts; the call and the tasks stay in Postgres
    and project files."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        policy = RetryPolicy(initial_interval=timedelta(seconds=30), maximum_attempts=3)
        try:
            await workflow.execute_activity(
                "meeting_tasks_propose",
                run_id,
                start_to_close_timeout=timedelta(minutes=10),
                heartbeat_timeout=timedelta(minutes=2),
                retry_policy=policy,
            )
            await workflow.execute_activity(
                "meeting_tasks_file",
                run_id,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=policy,
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "meeting_tasks_failure",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=policy,
            )
            raise


@workflow.defn(name=GROWTH_REPORT_WORKFLOW_NAME)
class GrowthReportWorkflow:
    """Make and email one Growth Channel Report (growth_report.py): triage, then the five
    companies' evidence and the AI answers side by side, the scores, the page and the email.
    History holds the request's run ID and counts; the lead, the evidence and the report stay in
    Postgres."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        policy = RetryPolicy(initial_interval=timedelta(seconds=30), maximum_attempts=3)
        try:
            triaged = await workflow.execute_activity(
                "growth_report_triage",
                run_id,
                start_to_close_timeout=timedelta(minutes=15),
                heartbeat_timeout=timedelta(minutes=3),
                retry_policy=policy,
            )
            verdict = (triaged or {}).get("verdict")
            if verdict == "report":
                answers = workflow.execute_activity(
                    "ai_answers_measure",
                    {"run_id": run_id, "stage": "growthreport"},
                    start_to_close_timeout=timedelta(minutes=40),
                    heartbeat_timeout=timedelta(minutes=2),
                    retry_policy=RetryPolicy(
                        maximum_attempts=3, maximum_interval=timedelta(minutes=1)
                    ),
                )
                collected = workflow.execute_activity(
                    "growth_report_collect",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=30),
                    heartbeat_timeout=timedelta(minutes=3),
                    retry_policy=policy,
                )
                outcomes = await asyncio.gather(answers, collected, return_exceptions=True)
                if isinstance(outcomes[1], BaseException):
                    raise outcomes[1]
                # AI answers that never came only leave their row off the page.
                await workflow.execute_activity(
                    "growth_report_score",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=15),
                    heartbeat_timeout=timedelta(minutes=3),
                    retry_policy=policy,
                )
                await workflow.execute_activity(
                    "growth_report_build",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=2),
                    retry_policy=policy,
                )
            if verdict in {"report", "decline"}:
                await workflow.execute_activity(
                    "growth_report_send",
                    run_id,
                    start_to_close_timeout=timedelta(minutes=3),
                    retry_policy=policy,
                )
            await workflow.execute_activity(
                "growth_report_finish",
                run_id,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=policy,
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "growth_report_failure",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=policy,
            )
            raise


# Engines asked through model routes, and takes, in organic.ai_visibility (ai_visibility_run.py).
# Kept here as plain names: workflow code doesn't import activity modules.
AI_VISIBILITY_ROUTE_ENGINES = ("sol_web", "opus_web", "carbon_web", "kimi_web")
AI_VISIBILITY_TAKES = 2


@workflow.defn(name=AI_VISIBILITY_WORKFLOW_NAME)
class AIVisibilityWorkflow:
    """Measure the project's AI Visibility panel (ai_visibility_run.py): pin the panel, ask it
    on the DataForSEO engines and the model engines side by side, judge each question, store the
    week. History holds the run ID, engine keys, takes and counts; questions, answers and
    verdicts stay on receipts in Postgres."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        policy = RetryPolicy(initial_interval=timedelta(seconds=30), maximum_attempts=3)
        try:
            prepared = await workflow.execute_activity(
                "ai_visibility_prepare",
                run_id,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=3,
                    non_retryable_error_types=["WorkflowInputError"],
                ),
            )
            if (prepared or {}).get("verdict") == "measure":

                async def apps() -> None:
                    # The takes one after the other: each holds a few connections while its
                    # live engines answer. A take that never finishes leaves its answers off.
                    for take in range(1, AI_VISIBILITY_TAKES + 1):
                        try:
                            await workflow.execute_activity(
                                "ai_answers_measure",
                                {"run_id": run_id, "stage": f"aivis_t{take}"},
                                start_to_close_timeout=timedelta(minutes=75),
                                heartbeat_timeout=timedelta(minutes=2),
                                retry_policy=RetryPolicy(
                                    maximum_attempts=3, maximum_interval=timedelta(minutes=1)
                                ),
                            )
                        except ActivityError:
                            workflow.logger.warning(
                                "AI answers take needs attention",
                                extra={"run_id": run_id, "take": take},
                            )

                asks = [
                    workflow.execute_activity(
                        "ai_visibility_ask",
                        {"run_id": run_id, "engine": engine, "take": take},
                        # The worker asks a few at a time across all of them.
                        start_to_close_timeout=timedelta(hours=4),
                        heartbeat_timeout=timedelta(minutes=3),
                        retry_policy=policy,
                    )
                    for take in range(1, AI_VISIBILITY_TAKES + 1)
                    for engine in AI_VISIBILITY_ROUTE_ENGINES
                ]
                # An engine that never finished only leaves its answers off the week.
                await asyncio.gather(apps(), *asks, return_exceptions=True)
                await workflow.execute_activity(
                    "ai_visibility_judge",
                    run_id,
                    start_to_close_timeout=timedelta(hours=2),
                    heartbeat_timeout=timedelta(minutes=3),
                    retry_policy=policy,
                )
            await workflow.execute_activity(
                "ai_visibility_publish",
                run_id,
                start_to_close_timeout=timedelta(minutes=10),
                heartbeat_timeout=timedelta(minutes=3),
                retry_policy=policy,
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "ai_visibility_failure",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=policy,
            )
            raise


@workflow.defn(name=CRM_SYNC_WORKFLOW_NAME)
class CrmSyncWorkflow:
    """Read the CRM lists crm/universes.yaml maps into People, then report counts. History
    holds the run ID and counts; people stay in Postgres."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        policy = RetryPolicy(
            initial_interval=timedelta(seconds=30),
            maximum_attempts=3,
            non_retryable_error_types=["IntegrationAuthorizationError", "WorkflowInputError"],
        )
        try:
            counts = await workflow.execute_activity(
                "crm_sync_run",
                run_id,
                start_to_close_timeout=timedelta(minutes=20),
                heartbeat_timeout=timedelta(minutes=3),
                retry_policy=policy,
            )
            await workflow.execute_activity(
                "crm_sync_publish",
                {"run_id": run_id, "counts": counts},
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=policy,
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "crm_sync_failure",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=policy,
            )
            raise


@workflow.defn(name=HUBSPOT_HANDOVER_WORKFLOW_NAME)
class HubSpotHandoverWorkflow:
    """Match a project's open leads in its HubSpot and, when the run sends, add them. History
    holds the run ID and counts; people stay in Postgres."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        policy = RetryPolicy(
            initial_interval=timedelta(seconds=30),
            maximum_attempts=3,
            non_retryable_error_types=["IntegrationAuthorizationError", "WorkflowInputError"],
        )
        try:
            await workflow.execute_activity(
                "hubspot_handover_run",
                run_id,
                start_to_close_timeout=timedelta(minutes=30),
                heartbeat_timeout=timedelta(minutes=5),
                retry_policy=policy,
            )
            await workflow.execute_activity(
                "hubspot_handover_publish",
                run_id,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=policy,
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "hubspot_handover_failure",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=policy,
            )
            raise


@workflow.defn(name=RB2B_VISITOR_WORKFLOW_NAME)
class RB2BVisitorWorkflow:
    """One visitor RB2B posted: keep them in People, wait until PostHog has the visit, read it,
    rate them against the ICP file and update the list. A visit RB2B matched only to a company
    is judged, and people to contact there are found and rated (rb2b_company). History holds
    the run ID, the visit's outcome and the wait; the payload and the person stay in
    Postgres."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=timedelta(minutes=2) if minutes > 5 else None,
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=3,
                    non_retryable_error_types=[
                        "IntegrationAuthorizationError",
                        "WorkflowInputError",
                        "BillingError",
                    ],
                ),
            )

        try:
            kept = await call("rb2b_record")
            if kept["outcome"] == "person":
                if kept["wait"]:
                    await workflow.sleep(timedelta(seconds=kept["wait"]))
                await call("rb2b_enrich", minutes=8)
                await call("rb2b_rate", minutes=20)
                if workflow.patched("rb2b-warm-v1"):
                    await call("rb2b_warm", minutes=4)
                if workflow.patched("rb2b-notify-v1"):
                    await call("rb2b_notify")
            elif kept["outcome"] == "company" and workflow.patched("rb2b-company-v1"):
                # Only a company: is it worth chasing, and who to contact there.
                judged = await call("rb2b_company_judge", minutes=8)
                if judged["worth"]:
                    await call("rb2b_company_find", minutes=20)
                    await call("rb2b_company_rate", minutes=20)
                await call("rb2b_company_notify")
            await call("rb2b_publish", {"run_id": run_id, "outcome": kept["outcome"]})
        except BaseException as exc:
            await call("rb2b_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name="growth.onboarding_plan")
class GrowthOnboardingPlanWorkflow:
    """Read, write, save. Only the run identifier enters history; activities hold every result."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        try:
            await workflow.execute_activity(
                "growth_plan_prepare",
                run_id,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            # One activity owns the model sequence; each step is receipted, so a retry replays
            # completed steps from their effects and buys nothing twice.
            await workflow.execute_activity(
                "growth_plan_write",
                run_id,
                # About ten rounds of parallel steps, each allowed a 225-second model call.
                start_to_close_timeout=timedelta(minutes=40),
                heartbeat_timeout=timedelta(minutes=6),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            await workflow.execute_activity(
                "growth_plan_publish",
                run_id,
                start_to_close_timeout=timedelta(minutes=5),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
        except BaseException as exc:
            await workflow.execute_activity(
                "growth_plan_failure",
                failure_input(run_id, exc),
                start_to_close_timeout=timedelta(minutes=1),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )
            raise


@workflow.defn(name="growth.onboarding")
class GrowthOnboardingWorkflow:
    """Plan, hold for picks and connections, then set up; only run identifiers enter history."""

    def __init__(self) -> None:
        self._approved = False

    @workflow.signal(name="approve")
    async def approve(self) -> None:
        self._approved = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument, minutes=2):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )

        try:
            await call("growth_onboarding_prepare", run_id)
            child = await call("growth_onboarding_step", {"run_id": run_id, "step": "plan"})
            await workflow.execute_child_workflow(
                child["executor"],
                child["run_id"],
                id=child["temporal_workflow_id"],
                task_queue=workflow.info().task_queue,
                parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                cancellation_type=workflow.ChildWorkflowCancellationType.ABANDON,
            )
            review_required = await call("growth_onboarding_review", run_id)
            if review_required:
                await workflow.wait_condition(lambda: self._approved)
                await call("growth_onboarding_approval", run_id)
            started = await call("growth_onboarding_setup", run_id, minutes=5)
            for item in started:
                await workflow.start_child_workflow(
                    item["executor"],
                    item["run_id"],
                    id=item["temporal_workflow_id"],
                    task_queue=workflow.info().task_queue,
                    parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                    cancellation_type=workflow.ChildWorkflowCancellationType.ABANDON,
                )
            await call("growth_onboarding_report", run_id, minutes=5)
        except BaseException as exc:
            await call("growth_onboarding_failure", failure_input(run_id, exc))
            raise


@workflow.defn(name="connections.collect")
class ConnectionCollectionWorkflow:
    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, seconds=60, argument=run_id):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(seconds=seconds),
                retry_policy=RetryPolicy(maximum_attempts=3),
            )

        try:
            await call("collection_prepare")
            # The activity reads the pinned absolute deadline. Sleep uses no worker slot.
            bounded_history = workflow.patched("collection-bounded-wait-history-v1")
            polls = 0
            while not await call("collection_poll", 150):
                await workflow.sleep(timedelta(seconds=15))
                polls += 1
                if bounded_history and polls >= 500:
                    # A day waiting for Chrome must not exhaust Temporal's history limit.
                    # Preparation recovers the same Postgres job and absolute deadlines.
                    workflow.continue_as_new(run_id)
            await call("collection_publish", 180)
        except workflow.ContinueAsNewError:
            raise
        except BaseException as exc:
            await asyncio.shield(call("collection_failure", argument=failure_input(run_id, exc)))
            raise


# Both intelligence parents retry their judge once after a temporary provider failure;
# histories recorded before it replay without the retry step.
INTEL_JUDGE_RETRY_PATCH = "intel-judge-retry-v1"
# v2: up to two more judges, each after the latest attempt failed on a temporary failure or a
# Tin restart; the parent owns its judge's retries (Tin's own auto-retry skips children).
INTEL_JUDGE_RETRIES_PATCH = "intel-judge-retry-v2"
INTEL_JUDGE_RETRY_ATTEMPTS = (2, 3)


@workflow.defn(name="intel.world")
class IntelWorldWorkflow:
    """Today's world stories (intel_world): pull, snapshot, judge as a child, publish, post.

    History holds the run ID, fixed group names, counts and the judge's identifiers; items,
    stories, briefs and messages stay in Postgres and code.storage."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5, heartbeat=None, attempts=3):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=heartbeat,
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=attempts,
                    non_retryable_error_types=[
                        "IntegrationAuthorizationError",
                        "WorkflowInputError",
                        "BillingError",
                    ],
                ),
            )

        async def fetch(group: str):
            # A group that fails is recorded on its sources; the day goes on without it.
            try:
                await call(
                    "intel_world_fetch",
                    {"run_id": run_id, "group": group},
                    minutes=25,
                    heartbeat=timedelta(seconds=60),
                    attempts=2,
                )
            except ActivityError as exc:
                if is_cancelled_exception(exc):
                    raise

        try:
            prepared = await call("intel_world_prepare")
            # One group at a time: the trusted lane has four slots shared by every workflow.
            for group in prepared["groups"]:
                await fetch(group)
            await call("intel_world_load", minutes=10)

            async def judge(child: dict) -> None:
                # The judge's own run records why it stopped; collect decides what that means.
                with contextlib.suppress(Exception):
                    await workflow.execute_child_workflow(
                        child["executor"],
                        child["run_id"],
                        id=child["temporal_workflow_id"],
                        task_queue=workflow.info().task_queue,
                        parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                        cancellation_type=workflow.ChildWorkflowCancellationType.ABANDON,
                    )

            await judge(await call("intel_world_judge_start", minutes=10))
            if workflow.patched(INTEL_JUDGE_RETRIES_PATCH):
                for attempt in INTEL_JUDGE_RETRY_ATTEMPTS:
                    again = await call(
                        "intel_world_judge_retry",
                        {"run_id": run_id, "attempt": attempt},
                        minutes=10,
                    )
                    if not (again or {}).get("temporal_workflow_id"):
                        break
                    await judge(again)
            elif workflow.patched(INTEL_JUDGE_RETRY_PATCH):
                # One more judge only when the first died on a temporary provider failure.
                again = await call("intel_world_judge_retry", minutes=10)
                if (again or {}).get("temporal_workflow_id"):
                    await judge(again)
            await call("intel_world_judge_collect")
            await call("intel_world_unwrap", minutes=15, heartbeat=timedelta(minutes=2))
            # Publishing writes the world day, so nothing after it can hide a usable day.
            await call("intel_world_publish")
            try:
                await call("intel_world_post")
            except ActivityError as exc:
                # Slack never fails the run; its outcome is recorded with the post.
                if is_cancelled_exception(exc):
                    raise
            await call("intel_world_finish")
        except BaseException as exc:
            await call("intel_world_failure", failure_input(run_id, exc), minutes=1)
            raise


@workflow.defn(name="intel.daily")
class IntelDailyWorkflow:
    """A client's day of market intelligence (intel_daily): prepare, the fetch groups, the
    day's snapshot, the analyst as a child procedure, then the report and brief in Files and
    Slack. History holds the run ID, group names, counts and the child's ids; items, stories,
    the brief and messages stay in Postgres and Files. A fetch group or the Slack post failing
    never fails the run; no items, a failed analyst or a refused start does."""

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5, attempts=3, heartbeat=None):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=heartbeat,
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=attempts,
                    non_retryable_error_types=[
                        "IntegrationAuthorizationError",
                        "WorkflowInputError",
                        "BillingError",
                    ],
                ),
            )

        async def fetch(group: str) -> None:
            # A group that outruns its attempts is a gap in the day, recorded by its sources.
            try:
                await call(
                    "intel_daily_fetch",
                    {"run_id": run_id, "group": group},
                    minutes=25,
                    attempts=2,
                    heartbeat=timedelta(seconds=90),
                )
            except ActivityError as exc:
                if is_cancelled_exception(exc):
                    raise

        try:
            prepared = await call("intel_daily_prepare")
            # One group at a time: the trusted lane's few slots are shared by every workflow.
            for group in prepared["groups"]:
                await fetch(group)
            await call("intel_daily_load", minutes=10)

            async def analyst(child: dict) -> None:
                if (child or {}).get("temporal_workflow_id"):
                    # The analyst's own run records why it stopped; collect decides.
                    with contextlib.suppress(Exception):
                        await workflow.execute_child_workflow(
                            child["executor"],
                            child["run_id"],
                            id=child["temporal_workflow_id"],
                            task_queue=workflow.info().task_queue,
                            parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                            cancellation_type=workflow.ChildWorkflowCancellationType.ABANDON,
                        )

            await analyst(await call("intel_daily_judge_start", minutes=10))
            if workflow.patched(INTEL_JUDGE_RETRIES_PATCH):
                # Another analyst each time the latest died on a temporary failure.
                for attempt in INTEL_JUDGE_RETRY_ATTEMPTS:
                    again = await call(
                        "intel_daily_judge_retry",
                        {"run_id": run_id, "attempt": attempt},
                        minutes=10,
                    )
                    if not (again or {}).get("temporal_workflow_id"):
                        break
                    await analyst(again)
            elif workflow.patched(INTEL_JUDGE_RETRY_PATCH):
                # One more analyst only when the first died on a temporary provider failure.
                await analyst(await call("intel_daily_judge_retry", minutes=10))
            await call("intel_daily_judge_collect")
            await call("intel_daily_publish", minutes=15)
            try:
                await call("intel_daily_post")
            except ActivityError as exc:
                # Slack never fails the run; its outcome is recorded with the post.
                if is_cancelled_exception(exc):
                    raise
            await call("intel_daily_finish")
        except BaseException as exc:
            await call("intel_daily_failure", failure_input(run_id, exc), minutes=1)
            raise


@workflow.defn(name="client.weekly_update")
class WeeklyUpdateWorkflow:
    """A client's weekly update (client.weekly_update): pin the week, read it into the pack,
    the writer as a child procedure, the checked update in Files, one approval in Decisions
    (unless the saved workflow posts on its own), then Slack. History holds the run ID, the
    week's Monday and the writer's ids; the pack, the update and every message stay in Postgres
    and Files. A source missing or the Slack post failing never fails the run; a failed writer
    does. Discarding the Decision cancels the run, which then records nothing more; unanswered,
    it closes after REVIEW_DAYS."""

    def __init__(self) -> None:
        self._approved = False
        self._stopped = False

    @workflow.signal(name="approve")
    async def approve(self) -> None:
        self._approved = True

    @workflow.signal(name="stop")
    async def stop(self) -> None:
        self._stopped = True

    @workflow.run
    async def run(self, run_id: str) -> None:
        async def call(name, argument=run_id, *, minutes=5, attempts=3, heartbeat=None):
            return await workflow.execute_activity(
                name,
                argument,
                start_to_close_timeout=timedelta(minutes=minutes),
                heartbeat_timeout=heartbeat,
                retry_policy=RetryPolicy(
                    initial_interval=timedelta(seconds=30),
                    maximum_attempts=attempts,
                    non_retryable_error_types=[
                        "IntegrationAuthorizationError",
                        "WorkflowInputError",
                        "BillingError",
                    ],
                ),
            )

        async def writer(child: dict) -> None:
            if (child or {}).get("temporal_workflow_id"):
                # The writer's own run records why it stopped; collect decides.
                with contextlib.suppress(Exception):
                    await workflow.execute_child_workflow(
                        child["executor"],
                        child["run_id"],
                        id=child["temporal_workflow_id"],
                        task_queue=workflow.info().task_queue,
                        parent_close_policy=workflow.ParentClosePolicy.ABANDON,
                        cancellation_type=workflow.ChildWorkflowCancellationType.ABANDON,
                    )

        try:
            await call("weekly_update_prepare")
            await call(
                "weekly_update_gather", minutes=20, attempts=2, heartbeat=timedelta(seconds=90)
            )
            await writer(await call("weekly_update_writer_start", minutes=10))
            # Another writer each time the latest died on a temporary failure.
            for attempt in (2, 3):
                again = await call(
                    "weekly_update_writer_retry",
                    {"run_id": run_id, "attempt": attempt},
                    minutes=10,
                )
                if not (again or {}).get("temporal_workflow_id"):
                    break
                await writer(again)
            await call("weekly_update_collect")
            await call("weekly_update_publish", minutes=10)
            # Runs from before `posting` recorded no result here: they wait, as they did.
            review = await call("weekly_update_request_review")
            if not (review or {}).get("automatic"):
                try:
                    await workflow.wait_condition(
                        lambda: self._approved or self._stopped,
                        timeout=timedelta(days=WEEKLY_UPDATE_REVIEW_DAYS),
                    )
                except TimeoutError:
                    # Unanswered, the Decision closes unposted. An approval already on its way
                    # wins: expiry refuses once a reviewer is recorded, and the run waits for it.
                    if not (self._approved or self._stopped):
                        if await call("weekly_update_expire", minutes=2):
                            return
                        await workflow.wait_condition(lambda: self._approved or self._stopped)
            if self._stopped:
                return
            await call("weekly_update_record_approval", minutes=5)
            try:
                await call("weekly_update_post")
            except ActivityError as exc:
                # Slack never fails the run; its outcome is recorded with the post.
                if is_cancelled_exception(exc):
                    raise
            await call("weekly_update_finish")
        except BaseException as exc:
            # A discarded Decision cancels the run; it is already recorded as declined.
            if not self._stopped and not is_cancelled_exception(exc):
                await call("weekly_update_failure", failure_input(run_id, exc), minutes=1)
            raise


@workflow.defn(name=INTEL_X_SEED_WORKFLOW_NAME)
class IntelXListSeedWorkflow:
    """Seed one client's X List (intel_x_seed): create it, then add its accounts far apart.
    Started by intel.sources_seed's seed_x_list tool, or an operator's continuation; history
    holds the seeding's ID and each step's status."""

    @workflow.run
    async def run(self, seed_id: str) -> None:
        await run_intel_x_seed(seed_id)


def registered_workflows() -> list[type]:
    return [
        CodeWorkflow,
        ContentDraftDeliveryWorkflow,
        ProjectCodexExecution,
        StyleCaptureWorkflow,
        XDraftWorkflow,
        XStyleWorkflow,
        XFeedbackWorkflow,
        XPublishWorkflow,
        LinkedInPublishWorkflow,
        LinkedInPostSlotsWorkflow,
        LinkedInListenWorkflow,
        LinkedInResultsWorkflow,
        LinkedInEngagersWorkflow,
        LinkedInProfileViewersWorkflow,
        LinkedInConnectionsWorkflow,
        LinkedInFeedWorkflow,
        LinkedInInboxWorkflow,
        LinkedInRequestsWorkflow,
        LinkedInCampaignWorkflow,
        LinkedInMessagesWorkflow,
        RB2BVisitorWorkflow,
        IntelWorldWorkflow,
        IntelDailyWorkflow,
        WeeklyUpdateWorkflow,
        IntelXListSeedWorkflow,
        PeopleRateWorkflow,
        MeetingTasksWorkflow,
        GrowthReportWorkflow,
        AIVisibilityWorkflow,
        CrmSyncWorkflow,
        HubSpotHandoverWorkflow,
        OrganicTrafficSystemWorkflow,
        GrowthOnboardingWorkflow,
        GrowthOnboardingPlanWorkflow,
        ScheduledDispatchWorkflow,
        ContentPlanWorkflow,
        ConnectionCollectionWorkflow,
        DesignMdWorkflow,
        ProjectMemoryWorkflow,
        ScanReportWorkflow,
        SiteHealthWorkflow,
        VisibilityAuditWorkflow,
        OrganicAuditWorkflow,
        KeywordPlanWorkflow,
        PaidAdsAssessmentWorkflow,
        PaidAdsLaunchWorkflow,
        PaidAdsMonitorWorkflow,
        AwesomeSubmitWorkflow,
        PaymentRecoveryWorkflow,
        CharacterDesignWorkflow,
        CodexProcedureWorkflow,
        WeeklyBriefWorkflow,
        ProjectTaskWorkflow,
        EmailCampaignWorkflow,
        EmailRecipientWorkflow,
    ]


def registered_workflow_implementations() -> dict[str, type]:
    """Explicit executor-to-implementation map used by product catalog dispatch."""
    return {
        "connections.collect": ConnectionCollectionWorkflow,
        "workflow.code": CodeWorkflow,
        "style.capture": StyleCaptureWorkflow,
        "social.x_draft": XDraftWorkflow,
        "social.x_style": XStyleWorkflow,
        "social.x_revise": XFeedbackWorkflow,
        "social.x_publish": XPublishWorkflow,
        "social.linkedin_publish": LinkedInPublishWorkflow,
        "social.linkedin_post_slots": LinkedInPostSlotsWorkflow,
        LINKEDIN_LISTEN_WORKFLOW_NAME: LinkedInListenWorkflow,
        LINKEDIN_RESULTS_WORKFLOW_NAME: LinkedInResultsWorkflow,
        LINKEDIN_ENGAGERS_WORKFLOW_NAME: LinkedInEngagersWorkflow,
        LINKEDIN_PROFILE_VIEWERS_WORKFLOW_NAME: LinkedInProfileViewersWorkflow,
        LINKEDIN_CONNECTIONS_WORKFLOW_NAME: LinkedInConnectionsWorkflow,
        LINKEDIN_FEED_WORKFLOW_NAME: LinkedInFeedWorkflow,
        LINKEDIN_INBOX_WORKFLOW_NAME: LinkedInInboxWorkflow,
        LINKEDIN_REQUESTS_WORKFLOW_NAME: LinkedInRequestsWorkflow,
        LINKEDIN_CAMPAIGN_WORKFLOW_NAME: LinkedInCampaignWorkflow,
        LINKEDIN_MESSAGES_WORKFLOW_NAME: LinkedInMessagesWorkflow,
        RB2B_VISITOR_WORKFLOW_NAME: RB2BVisitorWorkflow,
        "intel.world": IntelWorldWorkflow,
        "intel.daily": IntelDailyWorkflow,
        "client.weekly_update": WeeklyUpdateWorkflow,
        PEOPLE_RATE_WORKFLOW_NAME: PeopleRateWorkflow,
        MEETING_TASKS_WORKFLOW_NAME: MeetingTasksWorkflow,
        GROWTH_REPORT_WORKFLOW_NAME: GrowthReportWorkflow,
        AI_VISIBILITY_WORKFLOW_NAME: AIVisibilityWorkflow,
        CRM_SYNC_WORKFLOW_NAME: CrmSyncWorkflow,
        HUBSPOT_HANDOVER_WORKFLOW_NAME: HubSpotHandoverWorkflow,
        "organic.traffic_system": OrganicTrafficSystemWorkflow,
        "growth.onboarding": GrowthOnboardingWorkflow,
        "growth.onboarding_plan": GrowthOnboardingPlanWorkflow,
        "content.plan": ContentPlanWorkflow,
        CREATIVE_CHARACTER_WORKFLOW_NAME: CharacterDesignWorkflow,
        WORKFLOW_NAME: DesignMdWorkflow,
        PROJECT_MEMORY_WORKFLOW_NAME: ProjectMemoryWorkflow,
        SCAN_REPORT_WORKFLOW_NAME: ScanReportWorkflow,
        SITE_HEALTH_WORKFLOW_NAME: SiteHealthWorkflow,
        VISIBILITY_AUDIT_WORKFLOW_NAME: VisibilityAuditWorkflow,
        "organic.audit": OrganicAuditWorkflow,
        "organic.keyword_plan": KeywordPlanWorkflow,
        PAID_ADS_ASSESSMENT_WORKFLOW_NAME: PaidAdsAssessmentWorkflow,
        PAID_ADS_LAUNCH_WORKFLOW_NAME: PaidAdsLaunchWorkflow,
        PAID_ADS_MONITOR_WORKFLOW_NAME: PaidAdsMonitorWorkflow,
        AWESOME_SUBMIT_WORKFLOW_NAME: AwesomeSubmitWorkflow,
        PAYMENT_RECOVERY_WORKFLOW_NAME: PaymentRecoveryWorkflow,
        CODEX_PROCEDURE_EXECUTOR: CodexProcedureWorkflow,
        WEEKLY_BRIEF_WORKFLOW_NAME: WeeklyBriefWorkflow,
        PROJECT_TASK_WORKFLOW_NAME: ProjectTaskWorkflow,
        EMAIL_CAMPAIGN_WORKFLOW_NAME: EmailCampaignWorkflow,
    }
