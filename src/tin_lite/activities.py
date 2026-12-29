from __future__ import annotations

import asyncio
import json
import logging
import re
import secrets
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, TypeVar
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import httpx
from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import analytics_brief, visitor_journal
from tin_lite.billing_contracts import BillingError
from tin_lite.code_storage import CodeStorage, reviewed_task_diff
from tin_lite.connection_collection import personal
from tin_lite.db import Database
from tin_lite.domain import (
    ARTIFACT_PATH,
    CODEX_PROCEDURE_EXECUTOR,
    EMAIL_CAMPAIGN_WORKFLOW_NAME,
    EMAIL_SHORTLIST_PATH,
    INTEL_PROVIDER,
    INTEL_WRITE_CAPABILITY,
    MEMORY_INDEX_PATH,
    PROJECT_MEMORY_WORKFLOW_NAME,
    PROJECT_TASK_WORKFLOW_NAME,
    QA_SIGNUP_WALKTHROUGH_WORKFLOW_NAME,
    SCAN_REPORT_PATH,
    SCAN_REPORT_WORKFLOW_NAME,
    SITE_HEALTH_WORKFLOW_NAME,
    STUDIO_PROVIDER,
    STUDIO_VOICE_CAPABILITY,
    TEST_IDENTITY_SMS_CAPABILITY,
    TEST_IDENTITY_WRITE_CAPABILITY,
    VISIBILITY_AUDIT_PATH,
    VISIBILITY_AUDIT_WORKFLOW_NAME,
    WEEKLY_BRIEF_WORKFLOW_NAME,
    IntegrationConnection,
    ProjectTestIdentity,
    RunStatus,
    StaleGenerationError,
    Workflow,
    WorkflowRun,
    site_health_report_path,
    visibility_evidence_path,
    weekly_brief_evidence_path,
    weekly_brief_path,
)
from tin_lite.e2b_runtime import (
    E2BRuntime,
    ProcedureDetached,
    RolloutSink,
    SandboxProcedureInput,
    SandboxTaskEvent,
    SandboxTaskInput,
)
from tin_lite.email_outreach import (
    build_campaign_plan,
    campaign_message_id,
    campaign_plan_path,
    parse_email_send_policy,
    parse_selected_shortlist,
    render_email_template,
)
from tin_lite.failures import (
    billing_refusal,
    classify,
    failure_payload,
    payload_failure,
    public_error_text,
    receipt_failure,
)
from tin_lite.failures import detail as failure_detail
from tin_lite.integrations import (
    GOOGLE_WORKSPACE_PROVIDER,
    GitHubFileChange,
    GitHubRepositorySnapshot,
    IntegrationDeliveryUnknownError,
    IntegrationError,
    IntegrationService,
    connected_repositories,
    load_pinned_integration_requirements,
)
from tin_lite.memory import (
    MemoryGardener,
    MemorySource,
    extract_owned_section,
    newest_sources,
    validate_memory_index,
)
from tin_lite.model_usage import model_usage_scope
from tin_lite.procedures import (
    BRANDED_DIAGRAM_VALIDATORS,
    GITHUB_PULL_REQUEST_RESULT,
    GITHUB_REPOSITORY_WORKSPACE,
    IDENTITY_REUSE_ACTIVE,
    PROJECT_ARTIFACT_RESULT,
    REVIEWED_DIAGRAM_VALIDATORS,
    PinnedCodexProcedure,
    artifact_host,
    build_procedure_pull_request_receipt,
    load_pinned_codex_procedure,
    procedure_checkpoint_path,
    procedure_receipt_path,
    recovered_pull_request_words,
    reference_path,
    settle_procedure_artifact,
    validate_procedure_artifact,
    validate_procedure_pull_request,
)
from tin_lite.publication import OutputCheckpoint, OutputConflictError, PublicationPendingError
from tin_lite.redaction import scrub_secrets
from tin_lite.repository_limits import REPOSITORY_MAX_BYTES, REPOSITORY_MAX_FILES
from tin_lite.rollouts import RolloutCapture
from tin_lite.scan import ScanReporter, ScanSource, validate_scan_report
from tin_lite.schedules import ScheduledWorkflowSkip, WorkflowSchedule, next_run_after
from tin_lite.settings import Settings
from tin_lite.site_health import (
    SiteHealthImprover,
    SiteHealthProposal,
    build_site_health_report,
    fetch_live_page_evidence,
    validate_site_health_model_route,
)
from tin_lite.system_wiki import read_system_wiki_document
from tin_lite.usage_capture import (
    ObservationAlreadyRecorded,
    external_usage_scope,
    observation_key,
)
from tin_lite.visibility import (
    ResponseCheckpoint,
    ResponseRequest,
    VisibilityAuditor,
    VisibilityProtocolError,
    VisibilityRecoveryError,
    VisibilitySource,
    read_visibility_response_checkpoint,
    validate_visibility_artifacts,
    validate_visibility_publication,
    visibility_publication_facts,
    visibility_response_checkpoint,
)
from tin_lite.weekly_brief import (
    WeeklyBriefReporter,
    WeeklyBriefSource,
    validate_weekly_brief_artifacts,
)
from tin_lite.workflow_prerequisites import (
    PrerequisiteError,
    can_wait_for_prerequisites,
    evaluate_prerequisites,
    pinned_artifact_revision,
    prerequisite_wait_run_ids,
    waited_evidence,
)
from tin_lite.x_web import configured as x_web_configured

SANDBOX_HEARTBEAT_SECONDS = 5
T = TypeVar("T")

if TYPE_CHECKING:
    from temporalio.client import Client

FAILURE_MESSAGE_LIMIT = 600
RESTART_WINDOW_SECONDS = 120
RESTART_SUFFIX = " (Tin had just restarted)"
AUTO_RETRY_START_KEY_PREFIX = "auto-retry:"
ONBOARDING_START_KEY_PREFIX = "onboarding:"
_FAILURE_MESSAGE_KEYS = ("reason", "error", "message", "detail")
# Errors that a second attempt can fix: the switchboard was restarting (HTTP 502/503/504
# from Caddy, refused or reset connections, sandbox -> switchboard call timeouts) or the
# E2B envd stream dropped. Model and validation failures never match.
_TRANSIENT_FAILURE_PATTERN = re.compile(
    r"\b50[234]\b|bad gateway|service unavailable|gateway time-?out"
    r"|connection (?:refused|reset|error|aborted)|remote(?:ly)? ?disconnected"
    r"|remoteprotocolerror|connect(?:ion)?(?: ?timeout| timed out)|read ?timeout|timed out"
    r"|\benvd\b|stream (?:closed|reset|error)",
    re.IGNORECASE,
)


def process_uptime_seconds() -> float:
    """Seconds since this switchboard process started, on the clock MCP get_run reports."""
    try:
        from tin_lite.mcp_server import SERVICE_STARTED_AT
    except Exception:  # pragma: no cover - the clock is optional for failure projection
        return float("inf")
    return (datetime.now(UTC) - SERVICE_STARTED_AT).total_seconds()


def restarted_recently() -> bool:
    return process_uptime_seconds() < RESTART_WINDOW_SECONDS


def failure_record(
    payload: dict | None,
    exc: BaseException | None = None,
    *,
    default: str = "workflow failed",
    restarted: bool | None = None,
) -> dict[str, str | None]:
    """What a run row stores for a failure: founder-safe message, kind, action and operator
    detail, as `project_failure` keyword arguments.

    A payload from `workflows.failure_fields` is already classified. An older payload's
    first reason key is kept as it was. An exception is classified here (failures.py), so
    library and driver text stays in the detail.
    """
    message = kind = action = detail = None
    carried = payload_failure(payload)
    if carried is not None:
        message, kind, action = carried.message, carried.kind, carried.action
        raw = payload.get("detail") if isinstance(payload, dict) else None
        detail = raw if isinstance(raw, str) else None
    elif isinstance(payload, dict):
        for key in _FAILURE_MESSAGE_KEYS:
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                message = value.strip()
                break
    if message is None and exc is not None:
        failure = classify(exc)
        message, kind, action = failure.message, failure.kind, failure.action
        detail = failure_detail(exc)
    if message is None:
        message = default
    message = scrub_secrets(message)
    if restarted is None:
        restarted = restarted_recently()
    if restarted and not message.endswith(RESTART_SUFFIX):
        message = message[: FAILURE_MESSAGE_LIMIT - len(RESTART_SUFFIX)] + RESTART_SUFFIX
    return {
        "error_message": message[:FAILURE_MESSAGE_LIMIT],
        "error_kind": kind,
        "error_action": action,
        "error_detail": scrub_secrets(detail) if detail else None,
    }


def failure_message(
    payload: dict | None,
    exc: BaseException | None = None,
    *,
    default: str = "workflow failed",
    restarted: bool | None = None,
) -> str:
    """The founder-safe failure text a run row stores."""
    return failure_record(payload, exc, default=default, restarted=restarted)["error_message"]


def transient_failure(message: str | None, *, restarted: bool = False) -> bool:
    """Whether one more attempt is worth starting without anyone changing anything."""
    if restarted:
        return True
    if not message:
        return False
    return _TRANSIENT_FAILURE_PATTERN.search(message) is not None


NEEDS_YOU_PREFIX = "no change: needs you:"
# A personal workflow's schedule whose saver left the project pauses with this.
AUTHOR_LEFT = (
    "This reads the LinkedIn of the member who saved it, and they're no longer on this "
    "project. Save your own copy to run it with your LinkedIn."
)


def blocked_by_setup(title) -> str | None:
    """What the founder must fix, when a no-change result says a setup problem stopped the run
    (its title starts "No change: needs you:"). Any other no-change is an ordinary quiet week."""
    text = " ".join(str(title or "").split())
    if not text.lower().startswith(NEEDS_YOU_PREFIX):
        return None
    return text[len(NEEDS_YOU_PREFIX) :].strip()[:500] or None


def procedure_project_revision(run, procedure, content_source):
    """The project revision a procedure's checkout pins, or None for the canonical head."""
    if procedure.output_validator in REVIEWED_DIAGRAM_VALIDATORS or (
        procedure.review_revision_context or {}
    ).get("project_revision"):
        return run.expected_head_sha
    if content_source is not None and content_source.get("assets"):
        # A page's figures and embeds are read where they were approved.
        return content_source["source_revision"]
    return None


class TinActivities:
    def _attempt_custody(self):
        """Lets a procedure outlive this worker (codex_api.AttemptCustody), or None.

        It needs Tin's credential key, to seal the secrets the sandbox holds, and a Temporal
        activity, whose worker says when it is stopping.
        """
        key = getattr(self._settings, "integration_credential_key", None)
        if key is None or not activity.in_activity():
            return None
        from tin_lite.codex_api import AttemptCustody, custody_cipher

        seal, unseal = custody_cipher(key.get_secret_value())
        return AttemptCustody(
            seal=seal, unseal=unseal, detach_when=activity.wait_for_worker_shutdown
        )

    async def _run_accounted_procedure(self, *, conn, run, sandbox_id, run_input, following=False):
        if not following and (
            getattr(run_input, "context", {}).get("output", {}).get("validator")
            in REVIEWED_DIAGRAM_VALIDATORS
        ):
            await self._sandboxes.prepare_diagram(
                sandbox_id=sandbox_id,
                brand_validator=(
                    run_input.context["output"]["validator"]
                    if run_input.context["output"]["validator"] in BRANDED_DIAGRAM_VALIDATORS
                    else None
                ),
            )
        if run_input.api_url is not None:
            from tin_lite.codex_api import run_api_attempt

            return await run_api_attempt(
                db=self._db,
                conn=conn,
                run=run,
                sandbox_id=sandbox_id,
                run_input=run_input,
                call=lambda api_input: self._sandboxes.run_procedure_and_kill(
                    sandbox_id=sandbox_id, run_input=api_input
                ),
                custody=self._attempt_custody() if run.executor == "codex.procedure" else None,
            )
        raise ValueError("Codex procedures require protected API execution")

    def __init__(
        self,
        *,
        database: Database,
        storage: CodeStorage,
        sandboxes: E2BRuntime,
        settings: Settings,
        memory_gardener: MemoryGardener | None = None,
        scan_reporter: ScanReporter | None = None,
        visibility_auditor: VisibilityAuditor | None = None,
        weekly_brief_reporter: WeeklyBriefReporter | None = None,
        site_health_improver: SiteHealthImprover | None = None,
        integrations: IntegrationService | None = None,
        temporal: Client | None = None,
    ) -> None:
        self._db = database
        self._storage = storage
        self._sandboxes = sandboxes
        self._settings = settings
        self._memory_gardener = memory_gardener
        self._scan_reporter = scan_reporter
        self._visibility_auditor = visibility_auditor
        self._weekly_brief_reporter = weekly_brief_reporter
        self._site_health_improver = site_health_improver
        self._integrations = integrations
        self._temporal = temporal

    @activity.defn(name="dispatch_scheduled_workflow")
    async def dispatch_scheduled_workflow(self, payload: dict[str, str]) -> dict[str, str]:
        from tin_lite.workflow_definitions import (
            ensure_schedule_allowed,
            resolve_execution_contract,
        )

        project_workflow_id = UUID(payload["project_workflow_id"])
        configured = await self._db.get_project_workflow(project_workflow_id, include_archived=True)
        if configured is None:
            # An archived configuration can still have an already queued occurrence.
            return {}
        if configured is not None:
            selected = await self._db.get_workflow(configured.workflow_id)
            if selected is not None and selected.executor == "workflow.code":
                from tin_lite.code_schedules import dispatch_code_schedule

                return await dispatch_code_schedule(self, configured, selected, payload)
        if configured.status == "archived":
            return {}
        if configured.status != "active" or configured.schedule is None:
            if configured.status == "paused" and configured.last_error:
                from tin_lite.code_schedules import pause_for_issue

                await pause_for_issue(self, configured, configured.last_error)
            # Postgres decides what runs. A paused, mid-save or failed configuration can still
            # receive an occurrence from the calendar Temporal holds; it starts nothing.
            return {}
        workflow_definition = await self._db.get_workflow(configured.workflow_id)
        if workflow_definition is None:
            raise RuntimeError("scheduled workflow definition is unavailable")
        workflow_definition = await resolve_execution_contract(
            storage=self._storage,
            workflow=workflow_definition,
            project_id=configured.project_id,
            revision=configured.definition_commit_sha,
            input_schema=configured.input_schema,
        )
        scheduled_for = datetime.fromisoformat(payload["scheduled_for"])
        schedule = WorkflowSchedule.model_validate(configured.schedule)
        ensure_schedule_allowed(workflow_definition.definition, schedule)
        if (schedule.end_at and scheduled_for >= schedule.end_at) or (
            schedule.start_at and scheduled_for < schedule.start_at
        ):
            await self._db.advance_project_workflow_schedule(
                project_workflow_id=configured.id,
                next_run_at=next_run_after(schedule, scheduled_for),
            )
            return {}
        if await self._db.consume_project_workflow_skip(
            project_workflow_id=configured.id,
            scheduled_for=scheduled_for,
        ):
            return {}
        # A schedule runs as the member who saved it, while they're still on the project, as
        # a code schedule does: model calls, service reads and private procedures all check
        # the run's starter. A personal workflow also acts through that member's LinkedIn.
        member = configured.created_by_clerk_user_id
        if not await self._db.has_project_access(
            project_id=configured.project_id, clerk_user_id=member
        ):
            from tin_lite.code_schedules import AUTHOR_LEFT_SCHEDULE, pause_for_issue

            await pause_for_issue(
                self,
                configured,
                AUTHOR_LEFT if personal(workflow_definition) else AUTHOR_LEFT_SCHEDULE,
            )
            return {}
        starter = {"started_by_clerk_user_id": member}
        from tin_lite import linkedin_slots

        if (
            workflow_definition.definition.get("key") == linkedin_slots.KEY
            and workflow_definition.project_id is None
        ):
            # A posting slot starts the publish run for the queue's next post, as the member who
            # queued it, or passes without a run when the queue is empty.
            return await linkedin_slots.dispatch_slot(
                self, configured, schedule, scheduled_for, payload["occurrence_id"]
            )
        evaluation = await evaluate_prerequisites(
            database=self._db,
            storage=self._storage,
            project_id=configured.project_id,
            workflow=workflow_definition,
            normalized_inputs=configured.inputs,
            can_wait=can_wait_for_prerequisites(workflow_definition),
        )
        selection = {}
        if (
            workflow_definition.definition.get("key") == "content.generate"
            and workflow_definition.project_id is None
            and not await self._db.get_run_by_start_key(
                project_id=configured.project_id,
                start_idempotency_key=f"schedule:{payload['occurrence_id']}",
            )
        ):
            from tin_lite import content_draft
            from tin_lite.code_schedules import pause_for_issue
            from tin_lite.content_draft_sources import (
                ScheduledDraftHold,
                scheduled_selection,
            )

            # A weekly draft selects the next plan article exactly as a manual start does.
            try:
                selection["draft_selection"] = await scheduled_selection(
                    database=self._db,
                    storage=self._storage,
                    integrations=self._integrations,
                    project_id=configured.project_id,
                    inputs=configured.inputs,
                    kinds=content_draft.supported_kinds(workflow_definition.definition),
                )
            except ScheduledDraftHold:
                await self._db.advance_project_workflow_schedule(
                    project_workflow_id=configured.id,
                    next_run_at=next_run_after(schedule, scheduled_for),
                    expected_settings_revision=configured.settings_revision,
                )
                return {}
            except (ValueError, KeyError, IntegrationError) as exc:
                from tin_lite.code_schedules import schedule_issue

                await pause_for_issue(self, configured, schedule_issue(exc))
                return {}
        try:
            run, created = await self._db.create_run(
                project_id=configured.project_id,
                workflow_id=configured.workflow_id,
                start_idempotency_key=f"schedule:{payload['occurrence_id']}",
                input_payload=configured.inputs,
                project_workflow_id=configured.id,
                definition_commit_sha=configured.definition_commit_sha,
                pinned_definition=workflow_definition.definition,
                trigger_source="schedule",
                scheduled_for=scheduled_for,
                prerequisite_evidence=(
                    evaluation.evidence(inputs=configured.inputs) if evaluation.results else None
                ),
                **selection,
                **starter,
            )
        except BillingError as exc:
            from tin_lite.code_schedules import pause_for_issue, schedule_issue

            if billing_refusal(exc).kind == "transient":
                # An earlier paid step is still settling: skip this occurrence only.
                await self._db.advance_project_workflow_schedule(
                    project_workflow_id=configured.id,
                    next_run_at=next_run_after(schedule, scheduled_for),
                    expected_settings_revision=configured.settings_revision,
                )
                return {}
            await pause_for_issue(self, configured, schedule_issue(exc))
            return {}
        except ScheduledWorkflowSkip:
            await self._db.advance_project_workflow_schedule(
                project_workflow_id=configured.id,
                next_run_at=next_run_after(schedule, scheduled_for),
                expected_settings_revision=configured.settings_revision,
            )
            return {}
        schedule = WorkflowSchedule.model_validate(configured.schedule)
        await self._db.advance_project_workflow_schedule(
            project_workflow_id=configured.id,
            next_run_at=next_run_after(schedule, scheduled_for),
        )
        if not created and run.status == RunStatus.FAILED:
            return {}
        # A retry can find the run it created before failing; it is not admitted yet.
        if created or run.status == RunStatus.PENDING:
            if evaluation.blocking:
                # A schedule cannot ask the founder to run something first; the failed run
                # projection is how the missing prerequisite becomes visible.
                error = PrerequisiteError.from_evaluation(
                    evaluation, workflow=workflow_definition, inputs=configured.inputs
                )
                await self._db.project_failure(
                    run_id=run.id, error_message=f"Prerequisite missing: {error}"
                )
                return {}
            try:
                if run.definition_commit_sha is None:
                    raise RuntimeError("scheduled run did not pin a definition commit")
                requirements = await load_pinned_integration_requirements(
                    storage=self._storage,
                    workflow=workflow_definition,
                    commit_sha=run.definition_commit_sha,
                )
                if requirements:
                    if self._integrations is None:
                        raise RuntimeError("integration service is unavailable")
                    await self._integrations.ensure_requirements(
                        project_id=configured.project_id,
                        requirements=requirements,
                    )
            except IntegrationError as exc:
                await self._db.project_failure(
                    run_id=run.id,
                    error_message=f"Integration unavailable: {exc}",
                )
                return {}
            except Exception as exc:
                await self._db.project_failure(
                    run_id=run.id,
                    error_message=failure_message(
                        {
                            "reason": (
                                "IntegrationPreflightError: workflow requirements could not be "
                                f"resolved: {_safe_failure(exc)}"
                            )
                        },
                        restarted=False,
                    ),
                )
                return {}
        awaited = prerequisite_wait_run_ids(run.prerequisite_evidence)
        return {
            "run_id": str(run.id),
            "executor": run.executor,
            "temporal_workflow_id": run.temporal_workflow_id,
            # Identifiers only: the child holds until these prerequisite runs finish.
            **({"prerequisite_wait": awaited} if awaited else {}),
        }

    @activity.defn(name="prerequisite_wait")
    async def prerequisite_wait(self, payload: dict[str, Any]) -> bool:
        """Whether a run admitted behind a running prerequisite should keep waiting.

        Once the awaited runs finish, or the workflow says the wait reached its limit, re-check
        the prerequisites from durable facts, pin the result with plain notes, and refuse the
        run before any work when a required prerequisite is still missing.
        """
        from tin_lite.workflow_definitions import resolve_execution_contract
        from tin_lite.workflow_inputs import WorkflowInputError

        run_id = UUID(str(payload["run_id"]))
        run = await self._require_run(run_id)
        evidence = run.prerequisite_evidence if isinstance(run.prerequisite_evidence, dict) else {}
        settled = evidence.get("waited")
        if isinstance(settled, dict):
            if settled.get("refused"):
                raise ApplicationError(
                    settled["refused"], type="PrerequisiteMissing", non_retryable=True
                )
            return False
        awaited = prerequisite_wait_run_ids(evidence)
        if not awaited or run.status not in {RunStatus.PENDING, RunStatus.RUNNING}:
            return False
        statuses: dict[str, str | None] = {}
        for text in awaited:
            upstream = await self._db.get_run(UUID(text))
            statuses[text] = upstream.status.value if upstream is not None else None
        if not payload.get("final") and any(
            status in {"pending", "running"} for status in statuses.values()
        ):
            waiting = evidence.get("waiting") or []
            await self._db.project_run_narration(
                run_id=run_id,
                summary=" ".join(str(view.get("note") or "") for view in waiting)[:240],
            )
            return True
        definition = await self._db.get_workflow(run.workflow_id)
        if definition is None:
            raise ApplicationError("This workflow is no longer available.", non_retryable=True)
        try:
            definition = await resolve_execution_contract(
                storage=self._storage,
                workflow=definition,
                project_id=run.project_id,
                revision=run.definition_commit_sha,
            )
        except (LookupError, WorkflowInputError) as exc:
            raise ApplicationError(
                f"Tin could not re-check this run's prerequisites: {exc}", non_retryable=True
            ) from None
        inputs = run.input or {}
        evaluation = await evaluate_prerequisites(
            database=self._db,
            storage=self._storage,
            project_id=run.project_id,
            workflow=definition,
            normalized_inputs=inputs,
        )
        record = waited_evidence(
            evaluation,
            workflow=definition,
            inputs=inputs,
            waited=evidence.get("waiting") or [],
            statuses=statuses,
            settled_at=datetime.now(UTC),
        )
        refused = record["waited"]["refused"]
        await self._db.record_prerequisite_wait(
            run_id=run_id,
            evidence=record,
            summary=refused or " ".join(record["notes"]) or None,
        )
        if refused:
            raise ApplicationError(refused, type="PrerequisiteMissing", non_retryable=True)
        return False

    @activity.defn(name="create_design_sandbox")
    async def create_design_sandbox(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:sandbox_create"
        operation = "sandbox_create"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            if existing is not None and existing.status == "failed":
                # Only sandbox creation is retryable here. The separate paid
                # model-attempt receipt is never reset or repurchased.
                await conn.execute(
                    "UPDATE effect_receipts SET status='started', error_message=NULL "
                    "WHERE execution_key=$1 AND operation='sandbox_create' AND status='failed'",
                    execution_key,
                )
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                previous = (existing.result or {}) if existing else {}
                modern = existing is None or previous.get("runner") == "design-api-adapter-v1"
                if existing is None:
                    # A failed preflight is not an old OAuth receipt on retry.
                    await self._db.save_effect_progress(
                        conn,
                        execution_key=execution_key,
                        result={"runner": "design-api-adapter-v1"},
                    )
                run = await self._require_run(run_id)
                from tin_lite import design_api
                from tin_lite.codex_api import execution_profile, is_api_contract, select_contract

                design = design_api.procedure(
                    getattr(self._settings, "sandbox_timeout_seconds", 900)
                )
                codex_auth = (existing.result or {}).get("codex_auth") if existing else None
                if codex_auth is None:
                    codex_auth = (
                        {"mode": "chatgpt_oauth"}
                        if not modern
                        else await select_contract(
                            db=self._db,
                            conn=conn,
                            run=run,
                            procedure=design,
                            settings=self._settings,
                        )
                    )
                creation = {
                    "codex_auth": codex_auth,
                    **({"runner": "design-api-adapter-v1"} if modern else {}),
                }
                if is_api_contract(codex_auth):
                    creation["timeout_seconds"] = (
                        (existing.result or {}).get("timeout_seconds") if existing else None
                    ) or design.sandbox.timeout_seconds
                    design = design_api.procedure(creation["timeout_seconds"])
                    creation["context"] = (
                        (existing.result or {}).get("context") if existing else None
                    ) or design.sandbox_context(inputs=run.input or {}, run_id=run.id)
                await self._db.save_effect_progress(
                    conn, execution_key=execution_key, result=creation
                )
                # Keep the auth pin intact, but never create an unsafe OAuth runner.
                execution_profile(design.sandbox, codex_auth)
                if is_api_contract(codex_auth) and run.status not in {
                    RunStatus.PENDING,
                    RunStatus.RUNNING,
                }:
                    raise StaleGenerationError("The design run is no longer active")
                project = await self._require_project(run.project_id)
                repo = await self._storage.get_repo(project.state_repo_id)
                expected_head_sha = await self._storage.head_sha(repo, project.canonical_branch)
                if expected_head_sha is None:
                    raise RuntimeError("project state repository has no canonical head")
                ephemeral_branch = f"generations/{run.id}/{run.generation}"
                sandbox_id = await self._sandboxes.create(
                    execution_key=execution_key,
                    run_id=str(run_id),
                    **(
                        {"profile": execution_profile(design.sandbox, codex_auth)}
                        if is_api_contract(codex_auth)
                        else {}
                    ),
                )
                leased_run = await self._db.attach_sandbox(
                    run_id=run_id,
                    sandbox_id=sandbox_id,
                    lease_owner=execution_key,
                    expected_head_sha=expected_head_sha,
                    ephemeral_branch=ephemeral_branch,
                    **({"require_active": True} if is_api_contract(codex_auth) else {}),
                )
                await self._db.mark_run_running(run_id)
                result = {
                    **creation,
                    "sandbox_id": sandbox_id,
                    "fencing_token": leased_run.fencing_token,
                    "ephemeral_branch": ephemeral_branch,
                    "expected_head_sha": expected_head_sha,
                }
                await self._db.complete_effect(conn, execution_key=execution_key, result=result)
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="sandbox_created",
                    details={"sandbox_id": sandbox_id},
                    dedupe_key=f"{execution_key}:sandbox_created",
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    @activity.defn(name="persist_design_artifact")
    async def persist_design_artifact(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:artifact_persist"
        operation = "artifact_persist"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            run = await self._require_run(run_id)
            project = await self._require_project(run.project_id)
            self._require_active_lease(run)
            if run.ephemeral_branch is None or run.expected_head_sha is None:
                raise RuntimeError("run lease has no durable branch metadata")
            recovered_artifact = await self._storage.read_ephemeral_artifact_if_exists(
                repo_id=project.state_repo_id,
                branch=run.ephemeral_branch,
                path=ARTIFACT_PATH,
            )
            if recovered_artifact is not None:
                self._validate_artifact(recovered_artifact)
                if run.sandbox_id is not None:
                    await self._sandboxes.kill(run.sandbox_id)
                await self._complete_artifact_persist(
                    conn=conn,
                    run_id=run_id,
                    execution_key=execution_key,
                    ephemeral_branch=run.ephemeral_branch,
                    sandbox_id=run.sandbox_id,
                    result={"reconciled_from_ephemeral_branch": True},
                )
                return

            from tin_lite import design_api
            from tin_lite.codex_api import execution_profile

            creation = await self._db.get_effect(f"{run_id}:sandbox_create")
            auth = (creation.result or {}).get("codex_auth") if creation else None
            auth = auth or {"mode": "chatgpt_oauth"}
            design = design_api.procedure(
                (creation.result or {}).get("timeout_seconds", 900) if creation else 900
            )
            profile = execution_profile(design.sandbox, auth)
            sandbox_id = await self._sandboxes.create(
                execution_key=f"{run_id}:sandbox_create",
                run_id=str(run_id),
                profile=profile,
            )
            if sandbox_id != run.sandbox_id:
                previous_sandbox_id = run.sandbox_id
                run = await self._db.attach_sandbox(
                    run_id=run_id,
                    sandbox_id=sandbox_id,
                    lease_owner=f"{run_id}:sandbox_create",
                    expected_head_sha=run.expected_head_sha,
                    ephemeral_branch=run.ephemeral_branch,
                )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="sandbox_recovered",
                    details={
                        "previous_sandbox_id": previous_sandbox_id,
                        "sandbox_id": sandbox_id,
                    },
                    dedupe_key=f"{execution_key}:sandbox_recovered:{sandbox_id}",
                )
            remotes = self._storage.sandbox_remotes(
                repo_id=project.state_repo_id,
                branch=run.ephemeral_branch,
                subject=f"run:{run.id}",
            )
            public_host = urlsplit(self._settings.switchboard_public_url).hostname
            if not public_host:
                raise RuntimeError("TIN_LITE_PUBLIC_URL must include a hostname")
            proxy_url = (
                self._settings.forward_proxy_url.get_secret_value()
                if self._settings.forward_proxy_url
                else None
            )
            # API auth replaces the login, not Git's fenced-egress transport.
            # The run-bound API relay itself bypasses this proxy via NO_PROXY.
            if public_host not in {"127.0.0.1", "localhost"} and proxy_url is None:
                raise RuntimeError("TIN_LITE_PROXY_URL is required outside local development")
            try:
                run_values = dict(
                    execution_key=execution_key,
                    canonical_url=remotes.canonical_url,
                    canonical_auth_header=remotes.canonical_auth_header,
                    canonical_branch=project.canonical_branch,
                    ephemeral_url=remotes.ephemeral_url,
                    ephemeral_auth_header=remotes.ephemeral_auth_header,
                    ephemeral_branch=run.ephemeral_branch,
                    proxy_url=proxy_url,
                    no_proxy=public_host,
                    rollout_sink=self._rollout_sink(
                        run_id=run_id,
                        generation=run.generation,
                        execution_key=execution_key,
                        stage="codex",
                        sandbox_id=sandbox_id,
                    ),
                )
                context = (creation.result or {}).get("context")
                if not isinstance(context, dict):
                    raise ValueError("The API design run has no pinned controller context")
                result = await self._await_with_heartbeats(
                    self._run_accounted_procedure(
                        conn=conn,
                        run=run,
                        sandbox_id=sandbox_id,
                        run_input=SandboxProcedureInput(
                            **run_values,
                            context=context,
                            output_path=ARTIFACT_PATH,
                            output_max_bytes=design.output_max_bytes,
                            isolated=True,
                            timeout_seconds=profile.timeout_seconds,
                            project_revision=run.expected_head_sha,
                            api_url=(
                                f"{self._settings.switchboard_public_url.rstrip('/')}"
                                f"/internal/codex-api/{run_id}/v1"
                            ),
                        ),
                    ),
                    details={"sandbox_id": sandbox_id, "stage": "codex"},
                )
                ephemeral_commit_sha = result.ephemeral_commit_sha
                if await self._sandboxes.is_running(sandbox_id):
                    raise RuntimeError("E2B sandbox still exists after explicit kill")
                artifact = await self._storage.read_ephemeral_artifact(
                    repo_id=project.state_repo_id,
                    branch=run.ephemeral_branch,
                    path=ARTIFACT_PATH,
                )
                self._validate_artifact(artifact)
                await self._complete_artifact_persist(
                    conn=conn,
                    run_id=run_id,
                    execution_key=execution_key,
                    ephemeral_branch=run.ephemeral_branch,
                    sandbox_id=sandbox_id,
                    result={
                        "ephemeral_commit_sha": ephemeral_commit_sha,
                        "sandbox_killed": True,
                    },
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    def _progress_sink(self, run_id: UUID) -> Callable[[str], Awaitable[None]]:
        """Project redacted controller narration to Postgres, never to Temporal."""

        async def sink(text: str) -> None:
            await self._db.project_run_narration(run_id=run_id, summary=text)

        return sink

    def _rollout_sink(
        self,
        *,
        run_id: UUID,
        generation: int,
        execution_key: str,
        stage: str,
        sandbox_id: str,
    ) -> RolloutSink:
        """Persist redacted Codex rollouts for one sandbox and record counts only."""

        async def sink(capture: RolloutCapture) -> None:
            inserted = await self._db.insert_run_rollouts(
                run_id=run_id,
                generation=generation,
                execution_key=execution_key,
                activity_attempt=activity.info().attempt if activity.in_activity() else 1,
                stage=stage,
                sandbox_id=sandbox_id,
                files=capture.files,
            )
            await self._db.add_activity(
                run_id=run_id,
                event_type="rollouts_captured",
                details={
                    "stage": stage,
                    "sandbox_id": sandbox_id,
                    "files": len(capture.files),
                    "inserted": inserted,
                    "bytes": sum(file.size_bytes for file in capture.files),
                    "stored_bytes": sum(len(file.content) for file in capture.files),
                    "truncated": sum(1 for file in capture.files if file.truncated),
                    "skipped": capture.skipped,
                    "error": capture.error,
                },
                audience="internal",
                dedupe_key=f"{execution_key}:rollouts_captured:{sandbox_id}",
            )

        return sink

    async def _fail_run(
        self,
        run_id: UUID,
        payload: dict | None,
        *,
        default: str = "workflow failed",
        exc: BaseException | None = None,
        message: str | None = None,
    ) -> str:
        """Store the failure with its reason, then start one retry if the cause was transient."""
        restarted = restarted_recently()
        record = (
            failure_record(payload, exc, default=default, restarted=restarted)
            if message is None
            else {"error_message": message}
        )
        await self._db.project_failure(run_id=run_id, **record)
        # The raw detail still decides a silent retry (a 502 or a reset connection), exactly
        # as the message did before failures were classified; the kind does not widen it.
        detail = record.get("error_detail")
        await self._auto_retry_after_failure(
            run_id,
            message=record["error_message"] + (f" {detail}" if detail else ""),
            restarted=restarted,
        )
        return record["error_message"]

    async def _auto_retry_eligible(self, run: WorkflowRun) -> bool:
        """Only unattended starts get a silent second attempt: schedules and onboarding setup.
        A child run (an intelligence judge) is never retried here: its parent owns its retries,
        and a retry started outside the parent would finish after the parent gave up on it."""
        if run.retry_of_run_id is not None:
            return False
        if (run.input or {}).get("parent_run_id"):
            return False
        if run.trigger_source == "schedule":
            return True
        read_start_key = getattr(self._db, "run_start_idempotency_key", None)
        if read_start_key is None:
            return False
        start_key = await read_start_key(run.id)
        return isinstance(start_key, str) and start_key.startswith(ONBOARDING_START_KEY_PREFIX)

    async def _delivered_something(self, run: WorkflowRun) -> bool:
        """Whether a failed run already reached outside Tin, so a second attempt could repeat
        it: a procedure that opened (or may have opened) its pull request."""
        if run.executor != CODEX_PROCEDURE_EXECUTOR:
            return True
        return await self._db.get_effect(f"{run.id}:procedure_canonical_commit") is not None

    async def _auto_retry_after_failure(
        self, run_id: UUID, *, message: str, restarted: bool
    ) -> UUID | None:
        """Start one more attempt of a failed unattended run: after a transient failure, or
        after any failure of a workflow that asks for it (retry_failed_scheduled_runs) and
        delivered nothing yet."""
        transient = transient_failure(message, restarted=restarted)
        run = await self._db.get_run(run_id)
        if run is None or run.status != RunStatus.FAILED:
            return None
        if not transient:
            from tin_lite.catalog import retries_failed_scheduled_runs

            if (
                run.trigger_source != "schedule"
                or not retries_failed_scheduled_runs(run.workflow_id)
                or await self._delivered_something(run)
            ):
                return None
        if not await self._auto_retry_eligible(run):
            return None
        start_key = f"{AUTO_RETRY_START_KEY_PREFIX}{run.id}"
        already = await self._db.get_run_by_start_key(
            project_id=run.project_id, start_idempotency_key=start_key
        )
        if already is not None:
            # An earlier attempt of this failure activity started the retry.
            return already.id
        if self._temporal is None:
            return None
        workflow_definition = await self._db.get_workflow(run.workflow_id)
        if workflow_definition is None:
            return None
        configured = None
        if run.project_workflow_id is not None:
            configured = await self._db.get_project_workflow(run.project_workflow_id)
            if configured is None or configured.project_id != run.project_id:
                return None
        started_by = run.started_by_clerk_user_id or (
            configured.created_by_clerk_user_id if configured is not None else None
        )
        if started_by is None:
            return None
        from tin_lite.run_service import start_workflow_run

        try:
            retry = await start_workflow_run(
                runtime=SimpleNamespace(
                    database=self._db,
                    storage=self._storage,
                    integrations=self._integrations,
                    temporal=self._temporal,
                ),
                settings=self._settings,
                workflow=workflow_definition,
                project_id=run.project_id,
                started_by_clerk_user_id=started_by,
                start_idempotency_key=start_key,
                input_payload=(
                    configured.inputs
                    if configured is not None
                    else {k: v for k, v in (run.input or {}).items() if k != "project_id"}
                ),
                project_workflow_id=run.project_workflow_id,
                definition_commit_sha=(
                    configured.definition_commit_sha
                    if configured is not None
                    else run.definition_commit_sha
                ),
                input_schema=configured.input_schema if configured is not None else None,
                trigger_source=run.trigger_source,
                trigger_client=run.trigger_client,
                started_by_oauth_client_id=run.started_by_oauth_client_id,
                retry_of_run_id=run.id,
            )
        except Exception as exc:
            activity.logger.warning(
                "automatic retry did not start",
                extra={"run_id": str(run.id), "error": _safe_failure(exc)},
            )
            return None
        await self._db.record_run_auto_retry(
            run_id=run.id,
            retry_run_id=retry.id,
            failure=message,
            restarted_recently=restarted,
            transient=transient,
        )
        return retry.id

    async def _await_with_heartbeats(
        self,
        operation: Awaitable[T],
        *,
        details: dict[str, str],
        procedure_run: WorkflowRun | None = None,
    ) -> T:
        task = asyncio.ensure_future(operation)
        try:
            while True:
                activity.heartbeat(details)
                if procedure_run is not None:
                    current = await self._require_run(procedure_run.id)
                    if (
                        current.status.value not in {"pending", "running"}
                        or not current.lease_active
                        or current.generation != procedure_run.generation
                        or current.fencing_token != procedure_run.fencing_token
                        or current.sandbox_id != procedure_run.sandbox_id
                    ):
                        raise StaleGenerationError("The procedure is no longer active")
                done, _ = await asyncio.wait({task}, timeout=SANDBOX_HEARTBEAT_SECONDS)
                if task in done:
                    return task.result()
        finally:
            if not task.done():
                task.cancel()
                with suppress(BaseException):
                    await asyncio.shield(task)

    async def _github_procedure_bundle(
        self,
        *,
        project_id: UUID,
        run_id: UUID,
        sandbox_id: str,
        expected_binding=None,
        repository: str | None = None,
    ):
        if self._integrations is None:
            raise RuntimeError("GitHub procedure workspace is unavailable")
        return await self._await_with_heartbeats(
            self._integrations.github_repository_bundle(
                project_id=project_id,
                execution_key=f"{run_id}:procedure_repository_workspace",
                run_id=run_id,
                **({"expected_binding": expected_binding} if expected_binding else {}),
                **({"repository": repository} if repository else {}),
            ),
            details={
                "sandbox_id": sandbox_id,
                "stage": "procedure_repository_workspace",
            },
        )

    async def _github_procedure_workspace(
        self,
        *,
        project_id: UUID,
        run_id: UUID,
        sandbox_id: str,
        expected_binding=None,
        repository: str | None = None,
    ):
        if self._integrations is None:
            raise RuntimeError("GitHub procedure workspace is unavailable")
        bundle = await self._github_procedure_bundle(
            project_id=project_id,
            run_id=run_id,
            sandbox_id=sandbox_id,
            **({"expected_binding": expected_binding} if expected_binding else {}),
            **({"repository": repository} if repository else {}),
        )
        evidence = await self._await_with_heartbeats(
            self._integrations.github_open_pull_requests(
                project_id=project_id,
                execution_key=f"{run_id}:procedure_open_pull_requests",
                base_branch=bundle.default_branch,
                run_id=run_id,
                **({"expected_binding": expected_binding} if expected_binding else {}),
                **({"repository": repository} if repository else {}),
            ),
            details={
                "sandbox_id": sandbox_id,
                "stage": "procedure_open_pull_requests",
            },
        )
        return bundle, evidence

    async def _procedure_target_repository(self, run, procedure) -> str | None:
        """The code repository this run's pull request goes to, pinned once; None is the
        website repository, as for every procedure that doesn't declare a code output."""
        if not procedure.code_repository_output:
            return None
        key = f"{run.id}:procedure_target_repository"
        async with self._db.effect_lock(key, "procedure_target_repository") as (conn, saved):
            if saved and saved.status == "completed":
                return saved.result["repository"]
            connection = await self._db.get_integration_connection(
                project_id=run.project_id, provider_key="infra.github"
            )
            names = [
                item["repository"]
                for item in connected_repositories(connection)
                if item["role"] == "code"
            ]
            # A run may name its repository; otherwise the first code repository is the app.
            wanted = (run.input or {}).get("expected_repository")
            website = connection.configuration.get("selected_repository") if connection else None
            target = (
                None
                if wanted and wanted == website
                else wanted
                if wanted in names
                else (names[0] if names else None)
            )
            await self._db.start_effect(
                conn, execution_key=key, operation="procedure_target_repository"
            )
            await self._db.complete_effect(conn, execution_key=key, result={"repository": target})
        return target

    async def _procedure_repositories(
        self, *, run, sandbox_id: str, primary: str | None, editable: bool
    ) -> tuple[list[dict[str, Any]], list[tuple[str, Any]]]:
        """Every connected repository, pinned once per run; snapshots of those beside the
        run's own workspace. A repository that can't be read is listed with why, and the
        run goes on without it."""
        if self._integrations is None:
            return [], []
        key = f"{run.id}:procedure_repositories"
        async with self._db.effect_lock(key, "procedure_repositories") as (conn, saved):
            if saved and saved.status == "completed":
                pinned = saved.result["repositories"]
            else:
                connection = await self._db.get_integration_connection(
                    project_id=run.project_id, provider_key="infra.github"
                )
                pinned = connected_repositories(connection)
                await self._db.start_effect(
                    conn, execution_key=key, operation="procedure_repositories"
                )
                await self._db.complete_effect(
                    conn, execution_key=key, result={"repositories": pinned}
                )
        listed: list[dict[str, Any]] = []
        archives: list[tuple[str, Any]] = []
        files_left, bytes_left = REPOSITORY_MAX_FILES, REPOSITORY_MAX_BYTES
        for item in pinned:
            name = item["repository"]
            if primary is not None and name.casefold() == primary.casefold():
                listed.append({**item, "path": "/home/user/project", "editable": editable})
                continue
            try:
                bundle = await self._await_with_heartbeats(
                    self._integrations.github_repository_bundle(
                        project_id=run.project_id,
                        execution_key=f"{run.id}:procedure_repository:{name}",
                        run_id=run.id,
                        **({"repository": name} if item["role"] == "code" else {}),
                    ),
                    details={"sandbox_id": sandbox_id, "stage": "procedure_repositories"},
                )
            except (IntegrationError, httpx.HTTPError) as exc:
                reason = public_error_text(exc, "GitHub could not provide a snapshot")
                listed.append({**item, "unavailable": reason[:200]})
                continue
            size = (
                len(bundle.archive)
                if isinstance(bundle.archive, (bytes, bytearray))
                else bundle.archive.seek(0, 2)
            )
            if bundle.repository != name:
                listed.append({**item, "unavailable": "the website repository changed"})
            elif bundle.file_count > files_left or size > bytes_left:
                listed.append(
                    {**item, "unavailable": "it does not fit beside the other repositories"}
                )
            else:
                files_left -= bundle.file_count
                bytes_left -= size
                listed.append(
                    {
                        **item,
                        "path": reference_path(name),
                        "editable": False,
                        "head_sha": bundle.head_sha,
                        "complete": bundle.complete,
                    }
                )
                archives.append((name, bundle.archive))
        return listed, archives

    async def _complete_artifact_persist(
        self,
        *,
        conn,
        run_id: UUID,
        execution_key: str,
        ephemeral_branch: str,
        sandbox_id: str | None,
        result: dict,
    ) -> None:
        await self._db.complete_effect(
            conn,
            execution_key=execution_key,
            result={"ephemeral_branch": ephemeral_branch, **result},
        )
        await self._db.add_activity(
            run_id=run_id,
            event_type="artifact_persisted",
            details={"ephemeral_branch": ephemeral_branch},
            dedupe_key=f"{execution_key}:artifact_persisted",
        )
        if sandbox_id is not None:
            await self._db.add_activity(
                run_id=run_id,
                event_type="sandbox_killed",
                details={"sandbox_id": sandbox_id},
                dedupe_key=f"{execution_key}:sandbox_killed",
            )

    @staticmethod
    def _validate_artifact(artifact: bytes) -> None:
        if not artifact or len(artifact) > 1_000_000:
            raise ValueError("DESIGN.md must contain between 1 byte and 1 MB")
        artifact.decode("utf-8")

    @activity.defn(name="commit_design_canonically")
    async def commit_design_canonically(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:canonical_commit"
        operation = "canonical_commit"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                await self._db.release_lease(run_id)
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                run = await self._require_run(run_id)
                project = await self._require_project(run.project_id)
                self._require_active_lease(run)
                if run.lease_owner is None or run.sandbox_id is None:
                    raise RuntimeError("run lease tuple is incomplete")
                if not await self._db.validate_lease(
                    project_id=run.project_id,
                    thread_id=run.thread_id,
                    generation=run.generation,
                    lease_owner=run.lease_owner,
                    fencing_token=run.fencing_token,
                    sandbox_id=run.sandbox_id,
                ):
                    raise StaleGenerationError("lease tuple no longer owns the session")
                if run.ephemeral_branch is None or run.expected_head_sha is None:
                    raise RuntimeError("run is missing its persisted branch metadata")
                artifact = await self._storage.read_ephemeral_artifact(
                    repo_id=project.state_repo_id,
                    branch=run.ephemeral_branch,
                    path=ARTIFACT_PATH,
                )
                if not artifact or len(artifact) > 1_000_000:
                    raise ValueError("DESIGN.md must contain between 1 byte and 1 MB")
                artifact.decode("utf-8")
                async with self._db.project_state_lock(conn, project.id):
                    canonical_sha = await self._storage.create_canonical_commit(
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        expected_head_sha=run.expected_head_sha,
                        artifact_path=ARTIFACT_PATH,
                        artifact=artifact,
                        execution_key=execution_key,
                        run_id=str(run_id),
                        validate_lease=lambda: self._validate_procedure_publication_lease(run),
                    )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={"canonical_commit_sha": canonical_sha},
                )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="canonical_commit_created",
                    details={"canonical_commit_sha": canonical_sha},
                    dedupe_key=f"{execution_key}:canonical_commit_created",
                )
                await self._db.release_lease(run_id)
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    @activity.defn(name="project_design_result")
    async def project_design_result(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:projection_update"
        operation = "projection_update"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                canonical = await self._db.get_effect(f"{run_id}:canonical_commit")
                if canonical is None or canonical.status != "completed" or canonical.result is None:
                    raise RuntimeError("canonical commit step has not completed")
                sha = str(canonical.result["canonical_commit_sha"])
                run = await self._require_run(run_id)
                project = await self._require_project(run.project_id)
                artifact_ref = f"code.storage://{project.state_repo_id}@{sha}/{ARTIFACT_PATH}"
                await self._db.project_success(
                    run_id=run_id,
                    canonical_commit_sha=sha,
                    artifact_ref=artifact_ref,
                    artifact_path=ARTIFACT_PATH,
                )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={"artifact_ref": artifact_ref},
                )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="projection_updated",
                    dedupe_key=f"{execution_key}:projection_updated",
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    @activity.defn(name="project_design_failure")
    async def project_design_failure(self, payload: dict[str, str]) -> None:
        run_id = UUID(payload["run_id"])
        run = await self._db.get_run(run_id)
        cleanup_error: Exception | None = None
        if run is not None and run.sandbox_id is not None:
            try:
                await self._sandboxes.kill(run.sandbox_id)
            except Exception as exc:
                cleanup_error = exc
        await self._fail_run(run_id, payload)
        await self._db.release_lease(run_id)
        if cleanup_error is not None:
            raise cleanup_error

    @activity.defn(name="garden_project_memory")
    async def garden_project_memory(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:memory_commit"
        operation = "memory_commit"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                if self._memory_gardener is None:
                    raise RuntimeError("project.memory requires a configured memory gardener")
                run = await self._require_run(run_id)
                reporter = await self._pinned_native_reporter(
                    run, self._memory_gardener, "project.memory"
                )
                project = await self._require_project(run.project_id)
                await self._db.mark_run_running(run_id)
                async with self._db.project_state_lock(conn, project.id):
                    source_runs = await self._db.list_memory_source_runs(
                        project_id=project.id,
                        exclude_run_id=run_id,
                    )
                    sources: list[MemorySource] = []
                    for source_run in source_runs:
                        if (
                            source_run.canonical_commit_sha is None
                            or source_run.artifact_path is None
                            or source_run.artifact_ref is None
                        ):
                            raise RuntimeError("memory source run has no durable artifact")
                        source_content = await self._storage.read_canonical_artifact(
                            repo_id=project.state_repo_id,
                            commit_sha=source_run.canonical_commit_sha,
                            path=source_run.artifact_path,
                        )
                        sources.append(
                            MemorySource(
                                run_id=source_run.id,
                                workflow_key=source_run.executor,
                                artifact_ref=source_run.artifact_ref,
                                content=source_content.decode("utf-8"),
                            )
                        )
                    owned_section: str | None = None
                    if project.memory_commit_sha is not None:
                        current_index = await self._storage.read_canonical_artifact_if_exists(
                            repo_id=project.state_repo_id,
                            commit_sha=project.memory_commit_sha,
                            path=MEMORY_INDEX_PATH,
                        )
                        if current_index is not None:
                            owned_section = extract_owned_section(current_index.decode("utf-8"))
                    await _refuse_repeated_model_request(
                        self._db, conn, run_id=run_id, step="memory", label="project memory"
                    )
                    # The newest sources that fit one gardener call; the activity records how
                    # many older ones were left for a later index.
                    kept = newest_sources(sources) if sources else []
                    with external_usage_scope(self._db, conn, run_id, "memory"):
                        memory_index = await self._await_with_heartbeats(
                            reporter.garden(
                                project_name=project.name,
                                sources=kept,
                                owned_section=owned_section,
                            ),
                            details={"stage": "memory_gardener"},
                        )
                    canonical_sha, changed = await self._storage.publish_state_document(
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        path=MEMORY_INDEX_PATH,
                        content=memory_index,
                        workflow_key=PROJECT_MEMORY_WORKFLOW_NAME,
                        execution_key=execution_key,
                        run_id=str(run_id),
                    )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="memory_gardened",
                    details={
                        "source_count": len(kept),
                        "dropped_source_count": len(sources) - len(kept),
                        "changed": changed,
                    },
                    dedupe_key=f"{execution_key}:memory_gardened",
                )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={
                        "canonical_commit_sha": canonical_sha,
                        "artifact_path": MEMORY_INDEX_PATH,
                        "changed": changed,
                        "source_run_ids": [str(source.run_id) for source in kept],
                    },
                )
            except BaseException as exc:
                await _record_effect_failure(self._db, conn, execution_key=execution_key, exc=exc)
                if isinstance(exc, ObservationAlreadyRecorded):
                    raise _interrupted_model_request("project memory") from exc
                raise

    @activity.defn(name="project_memory_result")
    async def project_memory_result(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:memory_projection"
        operation = "memory_projection"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                committed = await self._db.get_effect(f"{run_id}:memory_commit")
                if committed is None or committed.status != "completed" or committed.result is None:
                    raise RuntimeError("memory commit step has not completed")
                sha = str(committed.result["canonical_commit_sha"])
                path = str(committed.result["artifact_path"])
                run = await self._require_run(run_id)
                project = await self._require_project(run.project_id)
                content = await self._storage.read_canonical_artifact(
                    repo_id=project.state_repo_id,
                    commit_sha=sha,
                    path=path,
                )
                validate_memory_index(content, sources=[])
                artifact_ref = f"code.storage://{project.state_repo_id}@{sha}/{path}"
                await self._db.project_memory_success(
                    run_id=run_id,
                    canonical_commit_sha=sha,
                    artifact_ref=artifact_ref,
                    artifact_path=path,
                    memory_index=content.decode("utf-8"),
                )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="project_memory_updated",
                    details={"artifact_ref": artifact_ref},
                    summary="Project memory was updated.",
                    audience="product",
                    dedupe_key=f"{execution_key}:project_memory_updated",
                )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={"artifact_ref": artifact_ref},
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    @activity.defn(name="project_memory_failure")
    async def project_memory_failure(self, payload: dict[str, str]) -> None:
        await self._fail_run(UUID(payload["run_id"]), payload)

    @activity.defn(name="generate_scan_report")
    async def generate_scan_report(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:scan_commit"
        operation = "scan_commit"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                if self._scan_reporter is None:
                    raise RuntimeError("scan.report requires a configured scan reporter")
                run = await self._require_run(run_id)
                reporter = await self._pinned_native_reporter(
                    run, self._scan_reporter, "scan.report"
                )
                project = await self._require_project(run.project_id)
                if run.system_wiki_commit_sha is None:
                    raise RuntimeError("scan.report run has no pinned system wiki version")
                await self._db.mark_run_running(run_id)
                async with self._db.project_state_lock(conn, project.id):
                    system_ref, system_content = await read_system_wiki_document(
                        storage=self._storage,
                        commit_sha=run.system_wiki_commit_sha,
                    )
                    sources = [
                        ScanSource(
                            label="system wiki · project scanning principles",
                            artifact_ref=system_ref.artifact_ref,
                            content=system_content,
                        )
                    ]
                    if (
                        project.memory_commit_sha is not None
                        and project.memory_index_path is not None
                    ):
                        memory_content = await self._storage.read_canonical_artifact(
                            repo_id=project.state_repo_id,
                            commit_sha=project.memory_commit_sha,
                            path=project.memory_index_path,
                        )
                        sources.append(
                            ScanSource(
                                label="project memory",
                                artifact_ref=(
                                    f"code.storage://{project.state_repo_id}"
                                    f"@{project.memory_commit_sha}/{project.memory_index_path}"
                                ),
                                content=memory_content.decode("utf-8"),
                            )
                        )
                    else:
                        source_runs = await self._db.list_memory_source_runs(
                            project_id=project.id,
                            exclude_run_id=run_id,
                        )
                        for source_run in source_runs:
                            if source_run.executor == SCAN_REPORT_WORKFLOW_NAME:
                                continue
                            if (
                                source_run.canonical_commit_sha is None
                                or source_run.artifact_path is None
                                or source_run.artifact_ref is None
                            ):
                                raise RuntimeError("scan source run has no durable artifact")
                            source_content = await self._storage.read_canonical_artifact(
                                repo_id=project.state_repo_id,
                                commit_sha=source_run.canonical_commit_sha,
                                path=source_run.artifact_path,
                            )
                            sources.append(
                                ScanSource(
                                    label=source_run.executor,
                                    artifact_ref=source_run.artifact_ref,
                                    content=source_content.decode("utf-8"),
                                )
                            )
                    sources.append(
                        ScanSource(
                            label="current integration availability",
                            artifact_ref=f"tin.project://{project.id}/integrations",
                            content=await self._integration_evidence(project),
                        )
                    )
                    await _refuse_repeated_model_request(
                        self._db, conn, run_id=run_id, step="scan", label="project scan"
                    )
                    with external_usage_scope(self._db, conn, run_id, "scan"):
                        report = await self._await_with_heartbeats(
                            reporter.report(
                                project_name=project.name,
                                sources=sources,
                            ),
                            details={"stage": "scan_reporter"},
                        )
                    canonical_sha, changed = await self._storage.publish_state_document(
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        path=SCAN_REPORT_PATH,
                        content=report,
                        workflow_key=SCAN_REPORT_WORKFLOW_NAME,
                        execution_key=execution_key,
                        run_id=str(run_id),
                    )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="scan_report_created",
                    details={"source_count": len(sources), "changed": changed},
                    dedupe_key=f"{execution_key}:scan_report_created",
                )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={
                        "canonical_commit_sha": canonical_sha,
                        "artifact_path": SCAN_REPORT_PATH,
                        "changed": changed,
                        "source_refs": [source.artifact_ref for source in sources],
                    },
                )
            except BaseException as exc:
                await _record_effect_failure(self._db, conn, execution_key=execution_key, exc=exc)
                if isinstance(exc, ObservationAlreadyRecorded):
                    raise _interrupted_model_request("project scan") from exc
                raise

    @activity.defn(name="project_scan_result")
    async def project_scan_result(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:scan_projection"
        operation = "scan_projection"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                committed = await self._db.get_effect(f"{run_id}:scan_commit")
                if committed is None or committed.status != "completed" or committed.result is None:
                    raise RuntimeError("scan commit step has not completed")
                sha = str(committed.result["canonical_commit_sha"])
                path = str(committed.result["artifact_path"])
                source_refs = committed.result.get("source_refs")
                if not isinstance(source_refs, list) or not all(
                    isinstance(item, str) for item in source_refs
                ):
                    raise RuntimeError("scan commit has invalid source references")
                run = await self._require_run(run_id)
                project = await self._require_project(run.project_id)
                content = await self._storage.read_canonical_artifact(
                    repo_id=project.state_repo_id,
                    commit_sha=sha,
                    path=path,
                )
                validate_scan_report(
                    content,
                    sources=[
                        ScanSource(label="durable source", artifact_ref=ref, content="")
                        for ref in source_refs
                    ],
                )
                artifact_ref = f"code.storage://{project.state_repo_id}@{sha}/{path}"
                await self._db.project_success(
                    run_id=run_id,
                    canonical_commit_sha=sha,
                    artifact_ref=artifact_ref,
                    artifact_path=path,
                )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="scan_report_ready",
                    details={"artifact_ref": artifact_ref},
                    summary="Project scan report is ready.",
                    audience="product",
                    dedupe_key=f"{execution_key}:scan_report_ready",
                )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={"artifact_ref": artifact_ref},
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    @activity.defn(name="project_scan_failure")
    async def project_scan_failure(self, payload: dict[str, str]) -> None:
        await self._fail_run(UUID(payload["run_id"]), payload)

    @activity.defn(name="draft_site_health_improvement")
    async def draft_site_health_improvement(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:site_health_draft"
        operation = "site_health_draft"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                if self._site_health_improver is None or self._integrations is None:
                    raise RuntimeError("site.health_improve requires its trusted services")
                run = await self._require_run(run_id)
                if run.executor != SITE_HEALTH_WORKFLOW_NAME:
                    raise RuntimeError("run is not a site-health workflow")
                route_key = await self._pinned_site_health_model_route(run_id)
                inputs = run.input or {}
                site_url = inputs.get("site_url")
                focus = inputs.get("focus", "automatic")
                context = inputs.get("context", "")
                change_budget = inputs.get("change_budget", 1)
                if (
                    not isinstance(site_url, str)
                    or focus not in {"automatic", "accessibility", "technical_seo", "reliability"}
                    or not isinstance(context, str)
                    or len(context) > 2000
                    or not isinstance(change_budget, int)
                    or isinstance(change_budget, bool)
                    or not 1 <= change_budget <= 3
                ):
                    raise RuntimeError("site-health workflow inputs are invalid")
                await self._db.mark_run_running(run_id)
                snapshot = await self._await_with_heartbeats(
                    self._integrations.github_repository_snapshot(
                        project_id=run.project_id,
                        execution_key=f"{run_id}:github_snapshot",
                        run_id=run_id,
                    ),
                    details={"stage": "github_snapshot"},
                )
                live_page = await self._await_with_heartbeats(
                    fetch_live_page_evidence(site_url),
                    details={"stage": "site_health_probe"},
                )
                with model_usage_scope(run_id=run_id, step="site-health:draft", conn=conn):
                    proposal = await self._await_with_heartbeats(
                        self._site_health_improver.draft(
                            route_key=route_key,
                            site_url=site_url,
                            focus=focus,
                            context=context,
                            change_budget=change_budget,
                            live_page=live_page,
                            snapshot=snapshot,
                        ),
                        details={"stage": "site_health_model"},
                    )
                result = {
                    "proposal": proposal.receipt(),
                    "snapshot": {
                        "repository": snapshot.repository,
                        "default_branch": snapshot.default_branch,
                        "head_sha": snapshot.head_sha,
                        "paths": [item.path for item in snapshot.files],
                    },
                    "live_page": live_page.definition(),
                    "site_url": site_url,
                    "model_route": route_key,
                }
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result=result,
                )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="site_health_improvement_drafted",
                    details={
                        "repository": snapshot.repository,
                        "head_sha": snapshot.head_sha,
                        "file_count": len(proposal.files),
                    },
                    dedupe_key=f"{execution_key}:drafted",
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    @activity.defn(name="open_site_health_pull_request")
    async def open_site_health_pull_request(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:site_health_delivery"
        operation = "site_health_delivery"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                if self._integrations is None:
                    raise RuntimeError("site.health_improve requires GitHub")
                drafted = await self._db.get_effect(f"{run_id}:site_health_draft")
                if drafted is None or drafted.status != "completed" or drafted.result is None:
                    raise RuntimeError("site-health draft step has not completed")
                proposal_value = drafted.result.get("proposal")
                snapshot_value = drafted.result.get("snapshot")
                site_url = drafted.result.get("site_url")
                if (
                    not isinstance(proposal_value, dict)
                    or not isinstance(snapshot_value, dict)
                    or not isinstance(site_url, str)
                ):
                    raise RuntimeError("site-health draft receipt is invalid")
                proposal = SiteHealthProposal.from_receipt(proposal_value)
                repository = snapshot_value.get("repository")
                default_branch = snapshot_value.get("default_branch")
                head_sha = snapshot_value.get("head_sha")
                if not all(
                    isinstance(item, str) and item
                    for item in (repository, default_branch, head_sha)
                ):
                    raise RuntimeError("site-health repository snapshot is invalid")
                run = await self._require_run(run_id)
                project = await self._require_project(run.project_id)
                pull_request = await self._integrations.github_create_pull_request(
                    project_id=run.project_id,
                    execution_key=f"{run_id}:github_pull_request",
                    title=proposal.pull_request_title,
                    body=proposal.pull_request_body,
                    files=proposal.files,
                    base_branch=default_branch,
                    expected_base_sha=head_sha,
                    run_id=run_id,
                )
                snapshot = GitHubRepositorySnapshot(
                    repository=repository,
                    default_branch=default_branch,
                    head_sha=head_sha,
                    files=(),
                )
                report = build_site_health_report(
                    site_url=site_url,
                    snapshot=snapshot,
                    proposal=proposal,
                    pull_request_url=pull_request.url,
                    pull_request_number=pull_request.number,
                    pull_request_branch=pull_request.branch,
                )
                path = site_health_report_path(run_id)
                async with self._db.project_state_lock(conn, project.id):
                    canonical_sha, changed = await self._storage.publish_state_document(
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        path=path,
                        content=report,
                        workflow_key=SITE_HEALTH_WORKFLOW_NAME,
                        execution_key=execution_key,
                        run_id=str(run_id),
                    )
                result = {
                    "canonical_commit_sha": canonical_sha,
                    "artifact_path": path,
                    "artifact_changed": changed,
                    "pull_request_url": pull_request.url,
                    "pull_request_number": pull_request.number,
                    "pull_request_branch": pull_request.branch,
                    "repository": pull_request.repository,
                }
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result=result,
                )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="site_health_pull_request_opened",
                    details={
                        "repository": pull_request.repository,
                        "pull_request_url": pull_request.url,
                        "pull_request_number": pull_request.number,
                    },
                    dedupe_key=f"{execution_key}:pull_request_opened",
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    @activity.defn(name="project_site_health_result")
    async def project_site_health_result(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:site_health_projection"
        operation = "site_health_projection"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                delivery = await self._db.get_effect(f"{run_id}:site_health_delivery")
                if delivery is None or delivery.status != "completed" or delivery.result is None:
                    raise RuntimeError("site-health delivery step has not completed")
                run = await self._require_run(run_id)
                project = await self._require_project(run.project_id)
                sha = str(delivery.result["canonical_commit_sha"])
                path = str(delivery.result["artifact_path"])
                pull_request_url = str(delivery.result["pull_request_url"])
                pull_request_number = int(delivery.result["pull_request_number"])
                artifact_ref = f"code.storage://{project.state_repo_id}@{sha}/{path}"
                await self._db.project_success(
                    run_id=run_id,
                    canonical_commit_sha=sha,
                    artifact_ref=artifact_ref,
                    artifact_path=path,
                )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="site_health_pull_request_ready",
                    details={
                        "kind": "runs",
                        "status": "succeeded",
                        "external_url": pull_request_url,
                        "external_label": f"Review PR #{pull_request_number}",
                        "artifact_ref": artifact_ref,
                    },
                    summary=f"Site-health improvement is ready as PR #{pull_request_number}.",
                    audience="product",
                    dedupe_key=f"{execution_key}:pull_request_ready",
                )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={
                        "artifact_ref": artifact_ref,
                        "pull_request_url": pull_request_url,
                    },
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    @activity.defn(name="project_site_health_failure")
    async def project_site_health_failure(self, payload: dict[str, str]) -> None:
        await self._fail_run(UUID(payload["run_id"]), payload)

    @activity.defn(name="generate_visibility_audit")
    async def generate_visibility_audit(self, run_id_text: str) -> None:
        if self._visibility_auditor is None:
            raise RuntimeError("visibility.audit requires a configured visibility auditor")
        run_id = UUID(run_id_text)
        committed = await self._db.get_effect(f"{run_id}:visibility_commit")
        if committed is not None and committed.status == "completed":
            return
        run = await self._require_run(run_id)
        reporter = await self._pinned_native_reporter(
            run, self._visibility_auditor, "visibility.audit"
        )
        project = await self._require_project(run.project_id)
        raw_target_request = (run.input or {}).get("target", "this project")
        if not isinstance(raw_target_request, str):
            raise RuntimeError("visibility target input is invalid")
        target_request = raw_target_request.strip()
        if not 1 <= len(target_request) <= 200:
            raise RuntimeError("visibility target input is invalid")
        await self._db.mark_run_running(run_id)
        sources = await self._visibility_sources(run_id=run_id, project=project)

        panel = await self._await_with_heartbeats(
            self._visibility_effect(
                run_id=run_id,
                step_id="panel",
                operation="visibility_panel",
                execute=lambda checkpoint: reporter.prepare_panel(
                    project_name=project.name,
                    target_request=target_request,
                    sources=sources,
                    checkpoint=checkpoint,
                ),
            ),
            details={"stage": "visibility_panel"},
        )
        answer_tasks: list[Awaitable[dict]] = []
        answer_slots: list[tuple[str, str]] = []
        answer_limit = asyncio.Semaphore(3)

        async def answer_once(*, question_id: str, question_text: str, searched: bool) -> dict:
            mode = "searched" if searched else "probe"
            async with answer_limit:
                return await self._visibility_effect(
                    run_id=run_id,
                    step_id=f"answer:{question_id}:{mode}",
                    operation="visibility_answer",
                    execute=lambda checkpoint: reporter.answer(
                        question=question_text,
                        searched=searched,
                        checkpoint=checkpoint,
                    ),
                )

        for question in panel["questions"]:
            for mode, searched in (("searched", True), ("probe", False)):
                question_id = str(question["id"])
                question_text = str(question["text"])
                answer_slots.append((question_id, mode))
                answer_tasks.append(
                    answer_once(
                        question_id=question_id,
                        question_text=question_text,
                        searched=searched,
                    )
                )
        answers = await self._await_with_heartbeats(
            asyncio.gather(*answer_tasks, return_exceptions=True),
            details={"stage": "visibility_answers"},
        )
        # Let all dispatched calls save their receipts before projecting a failure.
        for answer in answers:
            if isinstance(answer, BaseException):
                raise answer
        grouped: dict[str, dict[str, dict]] = {}
        for (question_id, mode), answer in zip(answer_slots, answers, strict=True):
            grouped.setdefault(question_id, {})[mode] = answer
        measurements = [
            {
                "question_id": str(question["id"]),
                "searched": grouped[str(question["id"])]["searched"],
                "probe": grouped[str(question["id"])]["probe"],
            }
            for question in panel["questions"]
        ]
        adjudication = await self._await_with_heartbeats(
            self._visibility_effect(
                run_id=run_id,
                step_id="adjudication",
                operation="visibility_adjudication",
                execute=lambda checkpoint: reporter.adjudicate(
                    panel=panel,
                    measurements=measurements,
                    checkpoint=checkpoint,
                ),
            ),
            details={"stage": "visibility_adjudication"},
        )

        evidence_path = visibility_evidence_path(run_id)
        report, evidence = reporter.build_artifacts(
            run_id=str(run_id),
            project_name=project.name,
            target_request=target_request,
            source_refs=[source.artifact_ref for source in sources],
            panel=panel,
            measurements=measurements,
            adjudication=adjudication,
            evidence_path=evidence_path,
        )
        validate_visibility_artifacts(
            report, evidence, run_id=str(run_id), evidence_path=evidence_path
        )
        execution_key = f"{run_id}:visibility_commit"
        operation = "visibility_commit"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                async with self._db.project_state_lock(conn, project.id):
                    canonical_sha, changed = await self._storage.publish_state_documents(
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        documents={
                            VISIBILITY_AUDIT_PATH: report,
                            evidence_path: evidence,
                        },
                        workflow_key=VISIBILITY_AUDIT_WORKFLOW_NAME,
                        execution_key=execution_key,
                        run_id=str(run_id),
                    )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="visibility_audit_created",
                    details={
                        "panel_hash": panel["panel_hash"],
                        "question_count": len(panel["questions"]),
                        "changed": changed,
                    },
                    dedupe_key=f"{execution_key}:visibility_audit_created",
                )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={
                        "canonical_commit_sha": canonical_sha,
                        "artifact_path": VISIBILITY_AUDIT_PATH,
                        "evidence_path": evidence_path,
                        "source_refs": [source.artifact_ref for source in sources],
                        "changed": changed,
                        "publication": visibility_publication_facts(
                            run=run, canonical_sha=canonical_sha, report=report, evidence=evidence
                        ),
                    },
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    @activity.defn(name="project_visibility_result")
    async def project_visibility_result(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:visibility_projection"
        operation = "visibility_projection"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                committed = await self._db.get_effect(f"{run_id}:visibility_commit")
                if committed is None or committed.status != "completed" or committed.result is None:
                    raise RuntimeError("visibility commit step has not completed")
                sha = str(committed.result["canonical_commit_sha"])
                path = str(committed.result["artifact_path"])
                evidence_path = str(committed.result["evidence_path"])
                run = await self._require_run(run_id)
                project = await self._require_project(run.project_id)
                if path != VISIBILITY_AUDIT_PATH or evidence_path != visibility_evidence_path(
                    run_id
                ):
                    raise ValueError("visibility receipt has unexpected artifact paths")
                publication = committed.result.get("publication")
                if publication is None:
                    # Older completed commit receipts are immutable. Validate once
                    # under a separate receipt, then reuse it across projection retries.
                    publication = await self._legacy_visibility_publication(run, project, sha)
                validate_visibility_publication(publication, run=run, canonical_sha=sha)
                artifact_ref = f"code.storage://{project.state_repo_id}@{sha}/{path}"
                await self._db.complete_visibility_projection(
                    conn,
                    execution_key=execution_key,
                    run_id=run_id,
                    canonical_commit_sha=sha,
                    artifact_ref=artifact_ref,
                    artifact_path=path,
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    async def _legacy_visibility_publication(self, run, project, sha: str) -> dict:
        execution_key = f"{run.id}:visibility_publication_validation"
        operation = "visibility_publication_validation"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                validate_visibility_publication(existing.result, run=run, canonical_sha=sha)
                return existing.result
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                async with asyncio.timeout(60):
                    report = await self._storage.read_canonical_artifact(
                        repo_id=project.state_repo_id, commit_sha=sha, path=VISIBILITY_AUDIT_PATH
                    )
                    evidence = await self._storage.read_canonical_artifact(
                        repo_id=project.state_repo_id,
                        commit_sha=sha,
                        path=visibility_evidence_path(run.id),
                    )
                result = visibility_publication_facts(
                    run=run, canonical_sha=sha, report=report, evidence=evidence
                )
                await self._db.complete_effect(conn, execution_key=execution_key, result=result)
                return result
            except Exception as exc:
                await self._db.fail_effect(
                    conn, execution_key=execution_key, error_message=_safe_failure(exc)
                )
                raise

    @activity.defn(name="project_visibility_failure")
    async def project_visibility_failure(self, payload: dict[str, str]) -> None:
        await self._fail_run(UUID(payload["run_id"]), payload)

    @activity.defn(name="generate_weekly_brief")
    async def generate_weekly_brief(self, run_id_text: str) -> None:
        if self._weekly_brief_reporter is None:
            raise RuntimeError("project.weekly_brief requires a configured weekly brief reporter")
        run_id = UUID(run_id_text)
        run = await self._require_run(run_id)
        reporter = await self._pinned_native_reporter(
            run, self._weekly_brief_reporter, "project.weekly_brief"
        )
        project = await self._require_project(run.project_id)
        await self._db.mark_run_running(run_id)
        period_end = run.scheduled_for or run.created_at or datetime.now(UTC)
        period_start = period_end - timedelta(days=7)
        sources = await self._weekly_brief_sources(
            run_id=run_id,
            project=project,
            period_start=period_start,
            period_end=period_end,
        )
        result = await self._await_with_heartbeats(
            self._weekly_brief_effect(
                run_id=run_id,
                execute=lambda: reporter.report(
                    project_name=project.name,
                    period_start=period_start,
                    period_end=period_end,
                    inputs=run.input or {},
                    sources=sources,
                ),
            ),
            details={"stage": "weekly_brief"},
        )
        artifact_path = weekly_brief_path(period_end)
        evidence_path = weekly_brief_evidence_path(run_id)
        report, evidence = reporter.build_artifacts(
            run_id=str(run_id),
            artifact_path=artifact_path,
            evidence_path=evidence_path,
            result=result,
        )
        execution_key = f"{run_id}:weekly_brief_commit"
        operation = "weekly_brief_commit"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                async with self._db.project_state_lock(conn, project.id):
                    canonical_sha, changed = await self._storage.publish_state_documents(
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        documents={artifact_path: report, evidence_path: evidence},
                        workflow_key=WEEKLY_BRIEF_WORKFLOW_NAME,
                        execution_key=execution_key,
                        run_id=str(run_id),
                    )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="weekly_brief_created",
                    details={"source_count": len(sources), "changed": changed},
                    dedupe_key=f"{execution_key}:weekly_brief_created",
                )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={
                        "canonical_commit_sha": canonical_sha,
                        "artifact_path": artifact_path,
                        "evidence_path": evidence_path,
                        "changed": changed,
                    },
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn, execution_key=execution_key, error_message=_safe_failure(exc)
                )
                raise

    @activity.defn(name="project_weekly_brief_result")
    async def project_weekly_brief_result(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:weekly_brief_projection"
        operation = "weekly_brief_projection"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                committed = await self._db.get_effect(f"{run_id}:weekly_brief_commit")
                if committed is None or committed.status != "completed" or committed.result is None:
                    raise RuntimeError("weekly brief commit step has not completed")
                sha = str(committed.result["canonical_commit_sha"])
                path = str(committed.result["artifact_path"])
                evidence_path = str(committed.result["evidence_path"])
                run = await self._require_run(run_id)
                project = await self._require_project(run.project_id)
                content = await self._storage.read_canonical_artifact(
                    repo_id=project.state_repo_id, commit_sha=sha, path=path
                )
                evidence = await self._storage.read_canonical_artifact(
                    repo_id=project.state_repo_id, commit_sha=sha, path=evidence_path
                )
                validate_weekly_brief_artifacts(
                    content,
                    evidence,
                    artifact_path=path,
                    evidence_path=evidence_path,
                )
                artifact_ref = f"code.storage://{project.state_repo_id}@{sha}/{path}"
                await self._db.project_success(
                    run_id=run_id,
                    canonical_commit_sha=sha,
                    artifact_ref=artifact_ref,
                    artifact_path=path,
                )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="weekly_brief_ready",
                    details={"artifact_ref": artifact_ref},
                    summary="Your weekly project brief is ready.",
                    audience="product",
                    dedupe_key=f"{execution_key}:weekly_brief_ready",
                )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={"artifact_ref": artifact_ref},
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn, execution_key=execution_key, error_message=_safe_failure(exc)
                )
                raise

    @activity.defn(name="project_weekly_brief_failure")
    async def project_weekly_brief_failure(self, payload: dict[str, str]) -> None:
        await self._fail_run(UUID(payload["run_id"]), payload)

    @activity.defn(name="prepare_email_campaign")
    async def prepare_email_campaign(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:email_campaign_prepare"
        operation = "email_campaign_prepare"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                run = await self._require_run(run_id)
                if run.executor != EMAIL_CAMPAIGN_WORKFLOW_NAME:
                    raise RuntimeError("run is not an email campaign")
                if run.status is RunStatus.STOPPED:
                    raise RuntimeError("email campaign was stopped")
                project = await self._require_project(run.project_id)
                await self._db.mark_run_running(run_id)
                inputs = run.input or {}
                subject = str(inputs.get("subject", "")).strip()
                body = str(inputs.get("body", "")).strip()
                raw_follow_up = str(inputs.get("follow_up_body", "")).strip()
                follow_up_body = raw_follow_up or None
                follow_up_delay_days = (
                    int(inputs.get("follow_up_delay_days", 4)) if follow_up_body else None
                )
                send_interval_seconds = int(inputs.get("send_interval_seconds", 60))
                send_policy = parse_email_send_policy(
                    daily_send_cap=int(inputs.get("daily_send_cap", 25)),
                    send_interval_seconds=send_interval_seconds,
                    send_window_start=str(inputs.get("send_window_start", "09:00")),
                    send_window_end=str(inputs.get("send_window_end", "17:00")),
                    send_timezone=str(inputs.get("send_timezone", "UTC")),
                )
                workspace_connection = await self._db.get_integration_connection(
                    project_id=project.id,
                    provider_key=GOOGLE_WORKSPACE_PROVIDER,
                )
                required_capabilities = {
                    "gmail.messages.send",
                    "gmail.messages.read",
                    "gmail.history.read",
                }
                granted_capabilities = (
                    workspace_connection.configuration.get("granted_capabilities", [])
                    if workspace_connection is not None
                    else []
                )
                if (
                    workspace_connection is None
                    or workspace_connection.status != "connected"
                    or not workspace_connection.external_account_id
                    or not isinstance(granted_capabilities, list)
                    or not required_capabilities.issubset(granted_capabilities)
                ):
                    raise RuntimeError(
                        "Google Workspace does not grant the email campaign capabilities"
                    )
                # Read the shortlist exactly as admission found it, however many commits have
                # landed since. A retry keeps the revision an earlier attempt already recorded.
                campaign = await self._db.get_email_campaign(run_id)
                shortlist_commit_sha = (
                    campaign["source_commit_sha"]
                    if campaign is not None
                    else pinned_artifact_revision(run.prerequisite_evidence, EMAIL_SHORTLIST_PATH)
                )
                if shortlist_commit_sha is None:
                    # Runs admitted before admission pinned the shortlist look it up as before.
                    shortlist_history = await self._storage.canonical_file_history(
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        path=EMAIL_SHORTLIST_PATH,
                        limit=1,
                    )
                    if not shortlist_history:
                        raise RuntimeError("project state has no email shortlist revision")
                    shortlist_commit_sha = shortlist_history[0]["revision"]
                shortlist = await self._storage.read_canonical_artifact(
                    repo_id=project.state_repo_id,
                    commit_sha=shortlist_commit_sha,
                    path=EMAIL_SHORTLIST_PATH,
                )
                recipients = parse_selected_shortlist(
                    shortlist,
                    run_id=run_id,
                    subject=subject,
                    body=body,
                    follow_up_body=follow_up_body,
                )
                plan_path = campaign_plan_path(run_id)
                plan = build_campaign_plan(
                    run_id=run_id,
                    shortlist_path=EMAIL_SHORTLIST_PATH,
                    shortlist_commit_sha=shortlist_commit_sha,
                    recipients=recipients,
                    subject_template=subject,
                    body_template=body,
                    follow_up_template=follow_up_body,
                    follow_up_delay_days=follow_up_delay_days,
                    send_interval_seconds=send_interval_seconds,
                    daily_send_cap=send_policy.daily_send_cap,
                    send_window_start=send_policy.window_start.strftime("%H:%M"),
                    send_window_end=send_policy.window_end.strftime("%H:%M"),
                    send_timezone=send_policy.timezone,
                    sender_account=(
                        workspace_connection.external_account_label
                        or str(workspace_connection.configuration.get("email", "Google Workspace"))
                    ),
                )
                async with self._db.project_state_lock(conn, project.id):
                    plan_commit_sha, changed = await self._storage.publish_state_documents(
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        documents={plan_path: plan},
                        workflow_key=EMAIL_CAMPAIGN_WORKFLOW_NAME,
                        execution_key=execution_key,
                        run_id=str(run_id),
                    )
                await self._db.create_email_campaign(
                    run_id=run_id,
                    project_id=project.id,
                    connection_id=workspace_connection.id,
                    external_account_id=workspace_connection.external_account_id,
                    shortlist_path=EMAIL_SHORTLIST_PATH,
                    shortlist_commit_sha=shortlist_commit_sha,
                    plan_path=plan_path,
                    plan_commit_sha=plan_commit_sha,
                    follow_up_delay_days=follow_up_delay_days,
                    send_interval_seconds=send_interval_seconds,
                    daily_send_cap=send_policy.daily_send_cap,
                    send_window_start=send_policy.window_start,
                    send_window_end=send_policy.window_end,
                    send_timezone=send_policy.timezone,
                    recipients=recipients,
                )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="email_campaign_prepared",
                    details={"recipient_count": len(recipients), "changed": changed},
                    dedupe_key=f"{execution_key}:prepared",
                )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={
                        "plan_path": plan_path,
                        "plan_commit_sha": plan_commit_sha,
                        "recipient_count": len(recipients),
                    },
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn, execution_key=execution_key, error_message=_safe_failure(exc)
                )
                raise

    @activity.defn(name="request_email_campaign_review")
    async def request_email_campaign_review(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        campaign = await self._db.get_email_campaign(run_id)
        if campaign is None:
            raise RuntimeError("email campaign snapshot is unavailable")
        project = await self._require_project(campaign["project_id"])
        artifact_ref = (
            f"code.storage://{project.state_repo_id}@{campaign['review_commit_sha']}"
            f"/{campaign['review_path']}"
        )
        review_required = await self._db.request_human_review(
            run_id=run_id,
            canonical_commit_sha=campaign["review_commit_sha"],
            artifact_ref=artifact_ref,
            artifact_path=campaign["review_path"],
            summary=(
                f"Email campaign for {campaign['recipient_count']} recipient(s) is ready. "
                "Nothing will be sent until you approve it."
            ),
        )
        if not review_required:
            raise RuntimeError("email campaign must require explicit human approval")

    @activity.defn(name="record_email_campaign_approval")
    async def record_email_campaign_approval(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        await self._db.record_human_review(
            run_id=run_id,
            decision="approved",
            summary="You approved the exact email campaign snapshot.",
        )
        await self._db.approve_email_campaign(run_id=run_id)

    @activity.defn(name="list_email_campaign_recipients")
    async def list_email_campaign_recipients(self, run_id_text: str) -> list[str]:
        return [
            str(recipient_id)
            for recipient_id in await self._db.list_email_campaign_recipient_ids(
                run_id=UUID(run_id_text)
            )
        ]

    @activity.defn(name="reserve_email_campaign_delivery")
    async def reserve_email_campaign_delivery(self, payload: dict[str, str]) -> int:
        return await self._db.reserve_outreach_delivery(
            recipient_id=UUID(payload["recipient_id"]),
            stage=payload["stage"],
        )

    @activity.defn(name="send_email_campaign_recipient")
    async def send_email_campaign_recipient(self, payload: dict[str, str]) -> None:
        recipient_id = UUID(payload["recipient_id"])
        stage = payload["stage"]
        recipient = await self._db.get_email_campaign_recipient(recipient_id)
        if recipient is None:
            raise RuntimeError("email campaign recipient is unavailable")
        if recipient["campaign_status"] == "stopped":
            # The founder stopped the campaign: nothing more is started, and the recipient
            # ends as it stands instead of failing.
            await self._db.skip_outreach_delivery(
                execution_key=f"{recipient['campaign_run_id']}:email:{recipient_id}:{stage}",
                reason="campaign_stopped",
            )
            return
        if recipient["campaign_status"] not in {"approved", "running", "completed"}:
            raise RuntimeError("email campaign is not approved")
        campaign_input = recipient["campaign_input"]
        subject_template = str(campaign_input.get("subject", "")).strip()
        body_template = str(campaign_input.get("body", "")).strip()
        follow_up_template = str(recipient.get("effective_follow_up_body") or "").strip()
        if stage == "initial":
            if recipient["status"] in {
                "initial_sent",
                "replied",
                "follow_up_sent",
                "completed",
            }:
                return
            subject = render_email_template(subject_template, name=recipient["display_name"])
            body = render_email_template(body_template, name=recipient["display_name"])
            thread_id = None
            in_reply_to = None
        elif stage == "follow_up":
            if recipient["status"] in {"replied", "follow_up_sent", "completed"}:
                return
            if recipient["status"] != "initial_sent" or not follow_up_template:
                raise RuntimeError("email recipient is not ready for a follow-up")
            subject = render_email_template(subject_template, name=recipient["display_name"])
            subject = subject if subject.casefold().startswith("re:") else f"Re: {subject}"
            body = render_email_template(follow_up_template, name=recipient["display_name"])
            thread_id = recipient["provider_thread_id"]
            in_reply_to = campaign_message_id(
                f"{recipient['campaign_run_id']}:email:{recipient_id}:initial"
            )
        else:
            raise RuntimeError("email campaign stage is unsupported")
        execution_key = f"{recipient['campaign_run_id']}:email:{recipient_id}:{stage}"
        await self._db.start_outreach_delivery(execution_key=execution_key)
        try:
            sent = await self._integrations.workspace_send_message(
                project_id=recipient["project_id"],
                run_id=recipient["campaign_run_id"],
                connection_id=recipient["integration_connection_id"],
                external_account_id=recipient["external_account_id"],
                execution_key=execution_key,
                recipient_email=recipient["address"],
                recipient_name=recipient["display_name"],
                subject=subject,
                body=body,
                thread_id=thread_id,
                in_reply_to=in_reply_to,
            )
        except IntegrationDeliveryUnknownError:
            await self._db.fail_outreach_delivery(
                execution_key=execution_key,
                error_code="delivery_unconfirmed",
                unknown=True,
            )
            raise
        except Exception as exc:
            await self._db.fail_outreach_delivery(
                execution_key=execution_key,
                error_code=type(exc).__name__,
                unknown=False,
            )
            raise
        await self._db.record_email_sent(
            recipient_id=recipient_id,
            stage=stage,
            gmail_message_id=sent["id"],
            gmail_thread_id=sent["thread_id"],
            execution_key=execution_key,
        )
        await self._db.add_activity(
            run_id=recipient["campaign_run_id"],
            event_type="email_sent",
            details={"recipient_id": str(recipient_id), "stage": stage},
            dedupe_key=f"{execution_key}:activity",
        )

    @activity.defn(name="check_email_campaign_reply")
    async def check_email_campaign_reply(self, recipient_id_text: str) -> bool:
        recipient_id = UUID(recipient_id_text)
        recipient = await self._db.get_email_campaign_recipient(recipient_id)
        if recipient is None:
            raise RuntimeError("email campaign recipient is unavailable")
        if recipient["status"] == "replied":
            return True
        if recipient["status"] != "initial_sent":
            return False
        if recipient["provider_thread_id"] is None or recipient["initial_sent_at"] is None:
            raise RuntimeError("email recipient has no sent-message receipt")
        execution_key = f"{recipient['campaign_run_id']}:email:{recipient_id}:reply-check"
        replied = await self._integrations.workspace_thread_has_reply(
            project_id=recipient["project_id"],
            run_id=recipient["campaign_run_id"],
            connection_id=recipient["integration_connection_id"],
            external_account_id=recipient["external_account_id"],
            thread_id=recipient["provider_thread_id"],
            after=recipient["initial_sent_at"],
            execution_key=execution_key,
        )
        await self._db.record_email_reply_check(recipient_id=recipient_id, replied=replied)
        return replied

    @activity.defn(name="email_campaign_follow_up_delay")
    async def email_campaign_follow_up_delay(self, recipient_id_text: str) -> int:
        recipient = await self._db.get_email_campaign_recipient(UUID(recipient_id_text))
        if recipient is None:
            raise RuntimeError("email campaign recipient is unavailable")
        if recipient["campaign_status"] == "stopped":
            return 0
        campaign_input = recipient["campaign_input"]
        if not str(campaign_input.get("follow_up_body", "")).strip():
            return 0
        return int(recipient["follow_up_delay_days"] or 0)

    @activity.defn(name="complete_email_campaign_recipient")
    async def complete_email_campaign_recipient(self, recipient_id_text: str) -> None:
        await self._db.complete_email_recipient(recipient_id=UUID(recipient_id_text))

    @activity.defn(name="fail_email_campaign_recipient")
    async def fail_email_campaign_recipient(self, payload: dict[str, str]) -> None:
        await self._db.fail_email_recipient(
            recipient_id=UUID(payload["recipient_id"]),
            error_code=payload.get("reason", "recipient workflow failed"),
        )

    @activity.defn(name="complete_email_campaign")
    async def complete_email_campaign(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        campaign = await self._db.complete_email_campaign(run_id=run_id)
        if campaign is None:
            return  # Stopped: the run already says so, and nothing is projected as success.
        project = await self._require_project(campaign["project_id"])
        artifact_ref = (
            f"code.storage://{project.state_repo_id}@{campaign['review_commit_sha']}"
            f"/{campaign['review_path']}"
        )
        await self._db.project_success(
            run_id=run_id,
            canonical_commit_sha=campaign["review_commit_sha"],
            artifact_ref=artifact_ref,
            artifact_path=campaign["review_path"],
        )

    @activity.defn(name="project_email_campaign_failure")
    async def project_email_campaign_failure(self, payload: dict[str, str]) -> None:
        await self._db.fail_email_campaign(
            run_id=UUID(payload["run_id"]),
            error_code=payload.get("reason", "email campaign failed"),
        )

    @activity.defn
    async def resolve_codex_project(self, run_id_text: str) -> str:
        # The project comes from the authorized run, never a caller's queue key.
        run = await self._require_run(UUID(run_id_text))
        return str(run.project_id)

    @activity.defn
    async def prepare_codex_procedure(self, run_id_text: str) -> bool:
        from tin_lite import content_draft
        from tin_lite.content_draft_sources import ContentDraftSources

        run_id = UUID(run_id_text)
        _definition, procedure = await self._pinned_codex_procedure(run_id)
        if _definition.key == "client.weekly_update_writer":
            # The writer runs only as its active weekly update's child, on the parent's week.
            from tin_lite.weekly_update_activities import check_parent as weekly_parent

            await weekly_parent(self._db, await self._require_run(run_id))
        if procedure.services:
            await self._pin_procedure_connections(run_id, _definition, procedure)
        if procedure.optional_repository:
            from tin_lite.procedure_repository import select_repository

            await select_repository(self._db, await self._require_run(run_id), procedure)
        if procedure.output_validator == "brand-design-capture.v1":
            from tin_lite.brand_capture import BrandCaptureSources

            await self._await_with_heartbeats(
                BrandCaptureSources(
                    database=self._db, storage=self._storage, integrations=self._integrations
                ).prepare(await self._require_run(run_id), procedure),
                details={"stage": "brand_capture_preparation"},
            )
            return False
        from tin_lite import content_repository_delivery

        if _definition.id in content_repository_delivery.ADAPTER_WORKFLOW_IDS:
            run = await self._require_run(run_id)
            if run.status not in {RunStatus.PENDING, RunStatus.RUNNING}:
                return False
            if content_repository_delivery.repairs_site(run):
                return await self._prepare_website_repairs(run)
            if content_repository_delivery.installs_analytics(run):
                return await self._prepare_analytics_change(run)
            if content_repository_delivery.applies_plan(run):
                return await self._apply_plan(run)
            await content_repository_delivery.saved_source(self._db, run_id)
            await self._db.mark_run_running(run_id)
            await self._db.project_run_progress(
                run_id=run_id,
                mode="steps",
                current=1,
                total=3,
                step="prepare_article_delivery",
                summary="Approved article pinned. Waiting to adapt it to the website repository.",
            )
            return False
        if procedure.output_validator == "content-refresh.v1":
            return await self._prepare_content_refresh(run_id)
        if procedure.intel_scope is not None:
            # A judge runs only as its active intel parent's child, on the parent's day.
            from tin_lite.intel_judge import check_parent

            await check_parent(self._db, await self._require_run(run_id), procedure.intel_scope)
        if procedure.output_validator in content_draft.VALIDATORS:
            run = await self._require_run(run_id)
            if run.status.value not in {"pending", "running"}:
                raise StaleGenerationError("The draft is no longer active")
            from tin_lite.content_draft_sources import pinned_kinds

            context = await self._await_with_heartbeats(
                ContentDraftSources(
                    database=self._db, storage=self._storage, integrations=self._integrations
                ).prepare(
                    run,
                    output_validator=procedure.output_validator,
                    positioning=content_draft.POSITIONING_MARKER in procedure.prompt,
                    kinds=await pinned_kinds(self._storage, _definition, run),
                ),
                details={"stage": "content_draft_preparation"},
            )
            await self._db.mark_run_running(run_id)
            await self._db.project_run_progress(
                run_id=run_id,
                mode="steps",
                current=1,
                total=3,
                step="waiting_to_draft",
                summary=(
                    f"Ready to draft: {context['item']['title']}. Waiting for the writing worker."
                )[:240],
            )
        return False

    async def _prepare_website_repairs(self, run) -> bool:
        """A website.change run with the audit's changes: site-fix-v5's preparation of the
        rows it pinned. True when nothing is left to change; it then reports and ends."""
        from tin_lite import website_change_audit

        await self._db.mark_run_running(run.id)
        await self._db.project_run_progress(
            run_id=run.id,
            mode="steps",
            current=0,
            total=3,
            step="verify_source",
            summary="Checking the audit's changes on the live site and the repository.",
        )
        handled = await self._await_with_heartbeats(
            website_change_audit.prepare(
                database=self._db,
                storage=self._storage,
                integrations=self._integrations,
                run=run,
            ),
            details={"stage": "technical_verification"},
        )
        if not handled:
            await self._db.project_run_progress(
                run_id=run.id,
                mode="steps",
                current=1,
                total=3,
                step="prepare_patch",
                summary="Preparing one pull request for the audit's changes.",
            )
        return handled

    async def _prepare_analytics_change(self, run) -> bool:
        """A website.change run with Tin Analytics: fetch the approved reporter file once and
        check its SHA-256 before the session, which writes the rest."""
        from tin_lite import website_change_analytics

        await self._db.mark_run_running(run.id)
        await self._db.project_run_progress(
            run_id=run.id,
            mode="steps",
            current=1,
            total=3,
            step="prepare_analytics",
            summary="Preparing the change that puts Tin Analytics on your site.",
        )
        await self._await_with_heartbeats(
            website_change_analytics.prepare(
                database=self._db, integrations=self._integrations, run=run
            ),
            details={"stage": "website_change_analytics"},
        )
        return False

    async def _apply_plan(self, run) -> bool:
        """A website.change run with a planned patch (the blog index plan or a copy fix): no
        Codex session. Tin opens the pull request with the plan's files, merges it under the
        mode rules, and reports."""
        from tin_lite import website_change

        source = run.input["source"]
        module = website_change.patch_module(source)
        await self._db.mark_run_running(run.id)
        await self._db.project_run_progress(
            run_id=run.id,
            mode="steps",
            current=1,
            total=2,
            step=f"apply_{source}",
            summary=f"Opening a pull request with the {module.SPEC.noun}'s files.",
        )
        return await self._await_with_heartbeats(
            module.apply(
                database=self._db,
                storage=self._storage,
                integrations=self._integrations,
                run=run,
            ),
            details={"stage": f"website_change_{source}"},
        )

    async def _prepare_content_refresh(self, run_id: UUID) -> bool:
        """Pin the refresh's page and sources; with nothing due, report it and stop here."""
        from tin_lite import content_refresh
        from tin_lite.content_refresh_sources import ContentRefreshSources
        from tin_lite.run_reports import publish_run_report

        run = await self._require_run(run_id)
        if run.status.value not in {"pending", "running"}:
            raise StaleGenerationError("The refresh is no longer active")
        context = await self._await_with_heartbeats(
            ContentRefreshSources(
                database=self._db, storage=self._storage, integrations=self._integrations
            ).prepare(run),
            details={"stage": "content_refresh_preparation"},
        )
        await self._db.mark_run_running(run_id)
        if not context.get("page"):
            report = "\n".join(
                [
                    "# No page refresh this week",
                    "",
                    context.get("nothing_due") or "No page is due for a refresh.",
                    "",
                    "## Results of earlier refreshes",
                    "",
                    context["results_markdown"],
                    "",
                ]
            )
            await publish_run_report(
                database=self._db,
                storage=self._storage,
                run_id=run_id,
                workflow_key=content_refresh.KEY,
                prefix="content-refresh",
                path=f"reports/content-refresh/{run_id}.md",
                content=report.encode(),
                summary="No page is due for a refresh.",
            )
            return True
        await self._db.project_run_progress(
            run_id=run_id,
            mode="steps",
            current=1,
            total=3,
            step="waiting_to_refresh",
            summary=(
                f"Ready to refresh {context['page']['path']}. Waiting for the writing worker."
            )[:240],
        )
        return False

    @activity.defn(name="create_codex_procedure_sandbox")
    async def create_codex_procedure_sandbox(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:procedure_sandbox_create"
        operation = "procedure_sandbox_create"
        sandbox_id = None
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return
            if existing is not None and existing.status == "failed":
                # Only sandbox creation is retryable here. The separate paid
                # model-attempt receipt is never reset or repurchased.
                await conn.execute(
                    "UPDATE effect_receipts SET status='started', error_message=NULL "
                    "WHERE execution_key=$1 AND operation='procedure_sandbox_create' "
                    "AND status='failed'",
                    execution_key,
                )
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                previous = (existing.result or {}) if existing else {}
                modern = existing is None or previous.get("runner") == "procedure-api-v1"
                if existing is None:
                    # A failed preflight is not an old OAuth receipt on retry.
                    await self._db.save_effect_progress(
                        conn,
                        execution_key=execution_key,
                        result={"runner": "procedure-api-v1"},
                    )
                _workflow_definition, procedure = await self._pinned_codex_procedure(run_id)
                run = await self._require_run(run_id)
                from tin_lite import content_draft

                if (
                    procedure.output_validator in content_draft.VALIDATORS
                    and procedure.content_draft_context is None
                ):
                    raise ValueError("Prepare the selected draft sources before compute.")
                await self._check_private_attempt(run, _workflow_definition)
                from tin_lite.codex_api import execution_profile, select_contract

                codex_auth = previous.get("codex_auth")
                if codex_auth is None:
                    # Unmarked create attempts predate this pilot and keep OAuth.
                    codex_auth = (
                        {"mode": "chatgpt_oauth"}
                        if not modern
                        else await select_contract(
                            db=self._db,
                            conn=conn,
                            run=run,
                            procedure=procedure,
                            settings=self._settings,
                        )
                    )
                await self._db.save_effect_progress(
                    conn,
                    execution_key=execution_key,
                    result={
                        "codex_auth": codex_auth,
                        **({"runner": "procedure-api-v1"} if modern else {}),
                    },
                )
                if run.status.value not in {"pending", "running"}:
                    raise StaleGenerationError("The procedure is no longer active")
                project = await self._require_project(run.project_id)
                repo = await self._storage.get_repo(project.state_repo_id)
                expected_head_sha = await self._storage.head_sha(repo, project.canonical_branch)
                if procedure.content_draft_context is not None:
                    expected_head_sha = procedure.content_draft_context["project_revision"]
                if procedure.brand_capture_context is not None:
                    expected_head_sha = procedure.brand_capture_context["project_revision"]
                elif procedure.output_validator == "brand-design-capture.v1":
                    raise ValueError("Brand capture must pin its sources before compute")
                if procedure.output_validator == "content-refresh.v1":
                    if not (procedure.refresh_context or {}).get("page"):
                        raise ValueError("Prepare the refresh's page before compute.")
                    # The positioning and style files the refresh names, at that revision.
                    expected_head_sha = procedure.refresh_context["project_revision"]
                # New revision packets pin current reference files separately from
                # the original article's brief/style/evidence. Legacy packets keep
                # their existing checkout semantics.
                if revision_sha := (procedure.review_revision_context or {}).get(
                    "project_revision"
                ):
                    expected_head_sha = revision_sha
                if expected_head_sha is None:
                    raise RuntimeError("project state repository has no canonical head")
                if procedure.output_validator in BRANDED_DIAGRAM_VALIDATORS:
                    from tin_lite.brand_diagrams import prepare

                    await prepare(
                        self._storage,
                        project,
                        expected_head_sha,
                        validator=procedure.output_validator,
                    )
                if procedure.documents:
                    from tin_lite.procedure_documents import validate_document

                    for path, maximum in zip(
                        procedure.documents.destinations,
                        (procedure.output_max_bytes, procedure.documents.companion_max_bytes),
                        strict=True,
                    ):
                        entry = await self._storage.read_output_destination(
                            repo_id=project.state_repo_id,
                            revision=expected_head_sha,
                            path=path,
                        )
                        if entry is not None:
                            validate_document(entry[1], maximum)
                ephemeral_branch = f"procedures/{run.id}/{run.generation}"
                identity_id: str | None = None
                identity_mode: str | None = None
                if procedure.identity.enabled:
                    identity, identity_mode = await self._resolve_test_identity(
                        run=run, procedure=procedure
                    )
                    identity_id = str(identity.id)
                sandbox_id = await self._sandboxes.create(
                    execution_key=execution_key,
                    run_id=str(run_id),
                    profile=execution_profile(procedure.sandbox, codex_auth),
                )
                leased = await self._db.attach_sandbox(
                    run_id=run_id,
                    sandbox_id=sandbox_id,
                    lease_owner=execution_key,
                    expected_head_sha=expected_head_sha,
                    ephemeral_branch=ephemeral_branch,
                    require_active=True,
                )
                await self._db.mark_run_running(run_id)
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={
                        "sandbox_id": sandbox_id,
                        "fencing_token": leased.fencing_token,
                        "ephemeral_branch": ephemeral_branch,
                        "expected_head_sha": expected_head_sha,
                        "sandbox_profile": execution_profile(procedure.sandbox, codex_auth).profile,
                        "codex_auth": codex_auth,
                        "identity_id": identity_id,
                        "identity_mode": identity_mode,
                    },
                )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="procedure_sandbox_created",
                    dedupe_key=f"{execution_key}:sandbox_created",
                )
            except BaseException as exc:
                if sandbox_id is not None:
                    with suppress(Exception):
                        await self._sandboxes.kill(sandbox_id)
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    @activity.defn(name="persist_codex_procedure_artifact")
    async def persist_codex_procedure_artifact(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:procedure_artifact_persist"
        operation = "procedure_artifact_persist"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                if existing.result is None:
                    raise RuntimeError("completed procedure persist has no result")
                await self._db.complete_procedure_persist(
                    conn,
                    execution_key=execution_key,
                    run_id=run_id,
                    result=existing.result,
                    sandbox_killed=bool(existing.result.get("sandbox_killed")),
                )
                if not existing.result.get("sandbox_killed"):
                    await self._cleanup_persisted_procedure(conn, run_id, execution_key)
                return
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            run = await self._require_run(run_id)
            workflow_definition, procedure = await self._pinned_codex_procedure(run_id)
            project = await self._require_project(run.project_id)
            self._require_active_lease(run)
            if run.ephemeral_branch is None or run.expected_head_sha is None:
                raise RuntimeError("procedure run lease has no durable branch metadata")
            checkpoint_path = (
                procedure.output_path
                if procedure.result_kind == PROJECT_ARTIFACT_RESULT
                else procedure_checkpoint_path(run_id)
            )
            if checkpoint_path is None:
                raise RuntimeError("procedure result has no checkpoint path")
            recovered_revision = None
            from tin_lite import weekly_update_files

            # A weekly update's writer works for the team: its document, narration and closing
            # words never show on its run, which the client's members can open.
            team_folder = await weekly_update_files.team_folder_for(
                self._db, self._settings, run, workflow_definition.key
            )
            for_team = {"for_team": True} if team_folder else {}
            from tin_lite import content_repository_delivery
            from tin_lite.codex_api import (
                attempt_failure,
                attempt_key,
                follow_plan,
                record_attempt_failure,
            )

            api_attempt = await self._db.get_effect(attempt_key(run_id), conn=conn)

            repository_delivery = content_repository_delivery.adapts(run)
            # Every result is read at its checkpoint commit, so the recovered result keeps the
            # same sha a normal persist would: a pull request's merge, receipt and Slack note
            # read its patch from it (blog_publish, blog_announce).
            if run.ephemeral_branch != f"procedures/{run.id}/{run.generation}":
                raise RuntimeError("procedure checkpoint does not belong to this generation")
            recovered_revision = await self._storage.procedure_checkpoint_revision(
                repo_id=project.state_repo_id,
                branch=run.ephemeral_branch,
            )
            if (
                recovered_revision is None
                and api_attempt is not None
                and api_attempt.status == "completed"
                and (api_attempt.result or {}).get("generation") == run.generation
                and (api_attempt.result or {}).get("definition_commit_sha")
                == run.definition_commit_sha
            ):
                recovered_revision = (api_attempt.result or {}).get("procedure_revision")
            recovered = (
                await self._storage.read_procedure_checkpoint(
                    repo_id=project.state_repo_id,
                    revision=recovered_revision,
                    path=checkpoint_path,
                    # A pull request's checkpoint carries its screenshots: the larger bound.
                    binary=procedure.binary_output
                    or procedure.result_kind != PROJECT_ARTIFACT_RESULT,
                )
                if recovered_revision is not None
                else None
            )
            if recovered is not None:
                diagram_validation = {}
                if procedure.result_kind == PROJECT_ARTIFACT_RESULT:
                    recovered, recovered_revision = await self._settled_procedure_checkpoint(
                        run=run,
                        project=project,
                        procedure=procedure,
                        content=recovered,
                        revision=recovered_revision,
                    )
                    if procedure.output_validator in REVIEWED_DIAGRAM_VALIDATORS:
                        diagram_validation = {
                            "diagram_validation": await self._await_with_heartbeats(
                                self._sandboxes.validate_diagram(
                                    content=recovered,
                                    run_id=str(run_id),
                                    revision=recovered_revision,
                                ),
                                details={"stage": "diagram_validation"},
                                procedure_run=run,
                            )
                        }
                    summary = f"{workflow_definition.title} produced its result."
                    message = "The procedure result is ready."
                else:
                    manifest = validate_procedure_pull_request(recovered, spec=procedure)
                    if repository_delivery:
                        source = await content_repository_delivery.saved_source(self._db, run_id)
                        content_repository_delivery.validate_patch(manifest, source)
                    # The agent's summary and notes come back on the controller's stdout, which
                    # is gone; its checkpoint keeps the notes and the pull request's title.
                    summary, message = recovered_pull_request_words(manifest)
                if procedure.identity.enabled:
                    await self._reject_identity_leak(run_id=run_id, content=recovered)
                    await self._reject_card_leak(
                        run_id=run_id, procedure=procedure, content=recovered
                    )
                assets, dropped_assets = (
                    await self._procedure_assets(
                        run, project, procedure, recovered_revision, recovered
                    )
                    if recovered_revision is not None
                    and procedure.result_kind == PROJECT_ARTIFACT_RESULT
                    else ((), [])
                )
                await self._complete_procedure_persist(
                    conn=conn,
                    run_id=run_id,
                    execution_key=execution_key,
                    ephemeral_branch=run.ephemeral_branch,
                    sandbox_id=None,
                    result={
                        **for_team,
                        **({"dropped_assets": dropped_assets} if dropped_assets else {}),
                        "checkpoint_path": checkpoint_path,
                        "summary": summary,
                        "message": message,
                        "reconciled_from_ephemeral_branch": True,
                        **diagram_validation,
                        "sandbox_killed": False,
                        "result_kind": procedure.result_kind,
                        "ephemeral_commit_sha": recovered_revision,
                        **(
                            {
                                "checkpoint": OutputCheckpoint.create(
                                    run=run,
                                    revision=recovered_revision,
                                    path=checkpoint_path,
                                    media_type=procedure.output_media_type or "text/markdown",
                                    content=recovered,
                                    companions=await self._procedure_companions(
                                        run, project, procedure, recovered_revision
                                    ),
                                    assets=assets,
                                ).to_dict()
                            }
                            if recovered_revision is not None
                            and procedure.result_kind == PROJECT_ARTIFACT_RESULT
                            else {}
                        ),
                    },
                )
                await self._cleanup_persisted_procedure(conn, run_id, execution_key)
                return

            sandbox_id: str | None = None
            following = False
            try:
                from tin_lite import interrupted_procedure

                async def retain_interrupted(content=None):
                    if team_folder:
                        return
                    await interrupted_procedure.retain(
                        db=self._db,
                        conn=conn,
                        storage=self._storage,
                        run=run,
                        project=project,
                        spec=procedure,
                        base=await self._procedure_artifact_base(run=run, procedure=procedure),
                        content=content,
                    )

                # A procedure whose worker stopped (a deploy) runs on in its sandbox: this
                # attempt prepares the same inputs again and follows it to its result.
                following = (
                    api_attempt is not None
                    and follow_plan(
                        api_attempt,
                        run=run,
                        sandbox_id=run.sandbox_id,
                        custody=self._attempt_custody(),
                    )
                    is not None
                    and await self._sandboxes.is_running(run.sandbox_id)
                )
                if api_attempt is not None and not following:
                    sandbox_id = run.sandbox_id  # Cleanup the old attempt; never allocate another.
                    await record_attempt_failure(conn, attempt_key(run_id))
                    await retain_interrupted()
                    failure = attempt_failure(api_attempt.result or {})
                    raise ApplicationError(
                        str(failure), type=type(failure).__name__, non_retryable=True
                    )
                if following:
                    await self._db.add_activity(
                        run_id=run_id,
                        event_type="procedure_followed_after_restart",
                        details={
                            "sandbox_id": run.sandbox_id,
                            "activity_attempt": activity.info().attempt,
                        },
                        dedupe_key=(
                            f"{execution_key}:followed_after_restart:{activity.info().attempt}"
                        ),
                    )
                await self._check_private_attempt(run, workflow_definition)
                from tin_lite.codex_api import execution_profile, pinned_contract

                codex_auth = await pinned_contract(self._db, run_id, conn=conn)
                runtime_profile = execution_profile(procedure.sandbox, codex_auth)
                sandbox_id = await self._sandboxes.create(
                    execution_key=f"{run_id}:procedure_sandbox_create",
                    run_id=str(run_id),
                    profile=runtime_profile,
                )
                if following and sandbox_id != run.sandbox_id:
                    raise RuntimeError("The running procedure's sandbox was not found again")
                if sandbox_id != run.sandbox_id:
                    previous_sandbox_id = run.sandbox_id
                    run = await self._db.attach_sandbox(
                        run_id=run_id,
                        sandbox_id=sandbox_id,
                        lease_owner=f"{run_id}:procedure_sandbox_create",
                        expected_head_sha=run.expected_head_sha,
                        ephemeral_branch=run.ephemeral_branch,
                        require_active=True,
                    )
                    await self._db.add_activity(
                        run_id=run_id,
                        event_type="procedure_sandbox_recovered",
                        details={"previous_sandbox_id": previous_sandbox_id},
                        dedupe_key=f"{execution_key}:sandbox_recovered:{sandbox_id}",
                    )
                # The procedure pushes its output with this token when it finishes, which can be
                # long after 15 minutes (staging 2026-11-25: a 23-minute analyst lost its report
                # to an expired token). It lives as long as the sandbox, like the run's grants.
                remotes = self._storage.sandbox_remotes(
                    repo_id=project.state_repo_id,
                    branch=run.ephemeral_branch,
                    subject=f"run:{run.id}:procedure",
                    ttl=procedure.sandbox.timeout_seconds + 60,
                )
                public_host = urlsplit(self._settings.switchboard_public_url).hostname
                if not public_host:
                    raise RuntimeError("TIN_LITE_PUBLIC_URL must include a hostname")
                proxy_url = (
                    self._settings.forward_proxy_url.get_secret_value()
                    if self._settings.forward_proxy_url
                    else None
                )
                if public_host not in {"127.0.0.1", "localhost"} and proxy_url is None:
                    raise RuntimeError("TIN_LITE_PROXY_URL is required outside local development")
                workspace_archive: Any = None
                workspace_evidence: bytes | None = None
                workspace_context: dict[str, Any] | None = None
                # The repository this run edits or reads as its working directory, if any.
                primary_repository: str | None = None
                repositories_allowed = procedure.reference_repositories
                reference_archives: list[tuple[str, Any]] = []
                run_tools_url: str | None = None
                run_tools_grant: str | None = None
                requirements = await load_pinned_integration_requirements(
                    storage=self._storage,
                    workflow=workflow_definition,
                    commit_sha=run.definition_commit_sha,
                )
                workspace_requirement = next(
                    (
                        requirement
                        for requirement in requirements
                        if requirement.provider_key == GOOGLE_WORKSPACE_PROVIDER
                    ),
                    None,
                )
                payment_card = await self._load_run_card(run_id, procedure)
                identity_context: dict[str, str] | None = None
                redact: tuple[str, ...] = ()
                if procedure.identity.enabled:
                    if workspace_requirement is None:
                        raise RuntimeError("test identities require the Google Workspace mailbox")
                    identity = await self._db.get_test_identity_for_run(run_id=run_id)
                    if identity is None:
                        raise RuntimeError("procedure run has no test identity")
                    identity_mode = await self._db.get_test_identity_use_mode(run_id=run_id)
                    password = self._require_integrations().open_test_identity_password(identity)
                    identity_context = {
                        "identity_id": str(identity.id),
                        "email": identity.email,
                        "password": password,
                        "mode": identity_mode or "created",
                    }
                    # Identities minted before the number existed still get it: the number is
                    # Tin's, not the identity's, until a pool makes that distinction real.
                    test_phone = identity.phone_number or getattr(
                        self._settings, "test_phone_number", None
                    )
                    if getattr(self._settings, "test_phone_enabled", False) and test_phone:
                        identity_context["phone"] = test_phone
                    redact = (password,)
                if payment_card:
                    from tin_lite.payment_card_guard import card_secrets

                    redact += card_secrets(payment_card)
                if workspace_requirement is not None and not procedure.services:
                    workspace_connection = await self._connected_workspace(
                        project_id=run.project_id,
                        capabilities=workspace_requirement.capabilities,
                    )
                    granted = tuple(workspace_requirement.capabilities)
                    if procedure.identity.enabled:
                        granted = (*granted, TEST_IDENTITY_WRITE_CAPABILITY)
                        if identity_context is not None and "phone" in identity_context:
                            granted = (*granted, TEST_IDENTITY_SMS_CAPABILITY)
                    run_tools_grant = secrets.token_urlsafe(32)
                    await self._db.create_run_tool_grant(
                        run_id=run_id,
                        sandbox_id=sandbox_id,
                        token=run_tools_grant,
                        connection_id=workspace_connection.id,
                        external_account_id=workspace_connection.external_account_id or "",
                        provider_key=GOOGLE_WORKSPACE_PROVIDER,
                        capabilities=granted,
                        ttl_seconds=procedure.sandbox.timeout_seconds + 60,
                    )
                    run_tools_url = (
                        f"{self._settings.switchboard_public_url.rstrip('/')}"
                        "/internal/run-tools/mcp"
                    )
                if procedure.services:
                    from tin_lite.procedure_services import SERVICE_CAPABILITY, SERVICE_PROVIDER

                    run_tools_grant = secrets.token_urlsafe(32)
                    await self._db.create_run_tool_grant(
                        run_id=run_id,
                        sandbox_id=sandbox_id,
                        token=run_tools_grant,
                        connection_id=None,
                        external_account_id="",
                        provider_key=SERVICE_PROVIDER,
                        capabilities=(SERVICE_CAPABILITY,),
                        ttl_seconds=procedure.sandbox.timeout_seconds + 60,
                    )
                    run_tools_url = (
                        f"{self._settings.switchboard_public_url.rstrip('/')}"
                        "/internal/run-tools/mcp"
                    )
                if procedure.sandbox.studio:
                    # The studio toolkit's voice step calls the switchboard with this grant;
                    # a studio procedure cannot also mount Workspace tools because one sandbox
                    # carries exactly one run-tool grant.
                    if run_tools_grant is not None:
                        raise RuntimeError("studio procedures cannot also require Workspace tools")
                    run_tools_grant = secrets.token_urlsafe(32)
                    await self._db.create_run_tool_grant(
                        run_id=run_id,
                        sandbox_id=sandbox_id,
                        token=run_tools_grant,
                        connection_id=None,
                        external_account_id="",
                        provider_key=STUDIO_PROVIDER,
                        capabilities=(STUDIO_VOICE_CAPABILITY,),
                        ttl_seconds=procedure.sandbox.timeout_seconds + 60,
                    )
                    run_tools_url = (
                        f"{self._settings.switchboard_public_url.rstrip('/')}"
                        "/internal/run-tools/mcp"
                    )
                if procedure.intel_probes:
                    # intel.sources_seed: source checks, X search and the client's Slack
                    # channel on one grant (intel_sources_tools). X search is there only when
                    # Tin has an X session; the channel only when the run names the one an
                    # operator set for the client.
                    if run_tools_grant is not None:
                        raise RuntimeError("intel source checks cannot carry other run tools")
                    from tin_lite import intel_sources_tools, intel_x_seed

                    # Its own connection, named apart: `conn` is the activity's, used below.
                    async with self._db.pool.acquire() as setup_conn:
                        channel = await intel_sources_tools.readable_channel(
                            setup_conn, run.project_id, (run.input or {}).get("slack_channel")
                        )
                        can_seed = x_web_configured(self._settings) and (
                            await intel_x_seed.blocker(setup_conn, run.project_id) is None
                        )
                    run_tools_grant = secrets.token_urlsafe(32)
                    await self._db.create_run_tool_grant(
                        run_id=run_id,
                        sandbox_id=sandbox_id,
                        token=run_tools_grant,
                        connection_id=None,
                        external_account_id="",
                        provider_key=intel_sources_tools.PROVIDER,
                        capabilities=intel_sources_tools.capabilities(
                            procedure.intel_probes,
                            max_x_searches=(
                                procedure.x_searches if x_web_configured(self._settings) else 0
                            ),
                            slack_channel=channel,
                            x_list_seed=can_seed,
                        ),
                        ttl_seconds=procedure.sandbox.timeout_seconds + 60,
                    )
                    run_tools_url = (
                        f"{self._settings.switchboard_public_url.rstrip('/')}"
                        "/internal/run-tools/mcp"
                    )
                if (
                    procedure.x_searches
                    and run_tools_grant is None
                    and x_web_configured(self._settings)
                ):
                    # Public X search through Tin's own X account's session (x_search_tools).
                    # Without one the run simply has no X search and uses the web.
                    from tin_lite.x_search_tools import X_SEARCH_PROVIDER
                    from tin_lite.x_search_tools import capabilities as x_capabilities

                    run_tools_grant = secrets.token_urlsafe(32)
                    await self._db.create_run_tool_grant(
                        run_id=run_id,
                        sandbox_id=sandbox_id,
                        token=run_tools_grant,
                        connection_id=None,
                        external_account_id="",
                        provider_key=X_SEARCH_PROVIDER,
                        capabilities=x_capabilities(procedure.x_searches),
                        ttl_seconds=procedure.sandbox.timeout_seconds + 60,
                    )
                    run_tools_url = (
                        f"{self._settings.switchboard_public_url.rstrip('/')}"
                        "/internal/run-tools/mcp"
                    )
                intel_input: bytes | None = None
                intel_url: str | None = None
                intel_grant: str | None = None
                if procedure.intel_scope is not None:
                    # A judge reads its parent's snapshot and writes its stories and brief
                    # through this grant (intel_run_tools); it carries no other run tools.
                    if run_tools_grant is not None:
                        raise RuntimeError("intel judges cannot also carry run tools")
                    from tin_lite import intel_store

                    snapshot = await intel_store.get_snapshot(
                        self._db.pool, UUID(str((run.input or {}).get("parent_run_id")))
                    )
                    if snapshot is None:
                        raise RuntimeError("The day's intelligence snapshot is missing.")
                    intel_input = snapshot[0]
                    intel_grant = secrets.token_urlsafe(32)
                    await self._db.create_run_tool_grant(
                        run_id=run_id,
                        sandbox_id=sandbox_id,
                        token=intel_grant,
                        connection_id=None,
                        external_account_id="",
                        provider_key=INTEL_PROVIDER,
                        capabilities=(INTEL_WRITE_CAPABILITY,),
                        ttl_seconds=procedure.sandbox.timeout_seconds + 60,
                    )
                    intel_url = (
                        f"{self._settings.switchboard_public_url.rstrip('/')}"
                        "/internal/run-tools/intel"
                    )
                content_source = None
                if procedure.result_kind == GITHUB_PULL_REQUEST_RESULT:
                    technical = None
                    expected_binding = None
                    from tin_lite import content_repository_delivery

                    if content_repository_delivery.adapts(run):
                        content_source = await content_repository_delivery.saved_source(
                            self._db, run_id
                        )
                        expected_binding = content_repository_delivery.binding_from(content_source)
                    website_repairs = content_repository_delivery.repairs_site(run)
                    if website_repairs:
                        from tin_lite.technical_fix_execution import binding_from, prepared_result

                        technical = await prepared_result(self._db, run_id)
                        expected_binding = binding_from(technical)
                    analytics_source = None
                    if content_repository_delivery.installs_analytics(run):
                        analytics_source = await content_repository_delivery.saved_source(
                            self._db, run_id
                        )
                        expected_binding = content_repository_delivery.binding_from(
                            analytics_source
                        )
                    target = (
                        None
                        if expected_binding
                        else await self._procedure_target_repository(run, procedure)
                    )
                    bundle, open_pull_requests = await self._github_procedure_workspace(
                        project_id=run.project_id,
                        run_id=run_id,
                        sandbox_id=sandbox_id,
                        **({"expected_binding": expected_binding} if expected_binding else {}),
                        **({"repository": target} if target else {}),
                    )
                    workspace_archive = bundle.archive
                    workspace_evidence = open_pull_requests.document
                    primary_repository = bundle.repository
                    workspace_context = {
                        "provider_key": "infra.github",
                        "repository": bundle.repository,
                        "default_branch": bundle.default_branch,
                        "head_sha": bundle.head_sha,
                        "file_count": bundle.file_count,
                        "open_pull_request_count": open_pull_requests.pull_request_count,
                        "open_pull_request_file_count": open_pull_requests.file_count,
                        "open_pull_request_evidence_truncated": int(open_pull_requests.truncated),
                    }
                    if technical is not None:
                        workspace_context["technical_fix"] = technical
                    if website_repairs:
                        from tin_lite import website_change_audit

                        # The rows, publish mode and protected paths beside the plan.
                        workspace_context["website_change"] = website_change_audit.workspace(
                            await content_repository_delivery.saved_source(self._db, run_id)
                        )
                    if analytics_source is not None:
                        from tin_lite import website_change_analytics

                        # The approved pieces, with the reporter's exact bytes to copy.
                        workspace_context["website_change"] = website_change_analytics.workspace(
                            analytics_source,
                            await website_change_analytics.prepared_reporter(self._db, run_id),
                        )
                    if content_source is not None:
                        # website.change reads its change row, route and protected paths too.
                        workspace_context[
                            "website_change"
                            if run.workflow_id == content_repository_delivery.WEBSITE_CHANGE_ID
                            else "content_delivery"
                        ] = content_source
                elif procedure.workspace_kind == GITHUB_REPOSITORY_WORKSPACE:
                    from tin_lite.procedure_repository import select_repository

                    use_repository = await select_repository(self._db, run, procedure)
                    if use_repository:
                        # A read-only repository snapshot: Codex reads it and writes only the
                        # declared project artifact into the separate project-state checkout.
                        bundle = await self._github_procedure_bundle(
                            project_id=run.project_id,
                            run_id=run_id,
                            sandbox_id=sandbox_id,
                        )
                        if procedure.optional_repository:
                            selected = await self._db.get_effect(
                                f"{run.id}:procedure_repository_selection"
                            )
                            if bundle.repository != selected.result["repository"]:
                                raise ValueError("The selected source repository changed.")
                        workspace_archive = bundle.archive
                        primary_repository = bundle.repository
                        workspace_context = {
                            "provider_key": "infra.github",
                            "repository": bundle.repository,
                            "default_branch": bundle.default_branch,
                            "head_sha": bundle.head_sha,
                            "file_count": bundle.file_count,
                        }
                        workspace_context["complete"] = bundle.complete
                    else:
                        # The founder turned repository evidence off for this run.
                        repositories_allowed = False
                        workspace_context = {"kind": "project.state", "repository_available": False}
                if repositories_allowed:
                    repositories, reference_archives = await self._procedure_repositories(
                        run=run,
                        sandbox_id=sandbox_id,
                        primary=primary_repository,
                        editable=procedure.result_kind == GITHUB_PULL_REQUEST_RESULT,
                    )
                    if repositories:
                        workspace_context = {
                            **(workspace_context or {}),
                            "repositories": repositories,
                        }
                from tin_lite import ai_visibility_panel

                if procedure.workflow_key == ai_visibility_panel.KEY:
                    # How each question of the live panel did in the stored weeks, for a revision.
                    workspace_context = {
                        **(workspace_context or {}),
                        "ai_visibility_results": await ai_visibility_panel.results(
                            self._db, run.project_id
                        ),
                    }
                procedure_inputs: dict[str, object] = dict(run.input or {})
                run_files = ""
                if workflow_definition.key == weekly_update_files.WRITER_KEY:
                    # The week's data, read by the parent: a read-only folder in this sandbox.
                    reference_archives.append(
                        (
                            weekly_update_files.PACK_REFERENCE,
                            await weekly_update_files.pack_archive(self._db, self._storage, run),
                        )
                    )
                    run_files = weekly_update_files.pack_instruction(
                        str(procedure_inputs["week_start"])
                    )
                from tin_lite import content_draft
                from tin_lite.brand_capture import active_brand_files
                from tin_lite.procedures import procedure_state_dir

                state_dir = procedure_state_dir(workspace_archive is not None)
                brand_files = tuple(
                    f"{state_dir}/{path}"
                    for path in await active_brand_files(
                        self._storage,
                        project,
                        procedure_project_revision(run, procedure, content_source),
                    )
                )

                if procedure.output_validator in content_draft.VALIDATORS:
                    await self._db.project_run_progress(
                        run_id=run_id,
                        mode="steps",
                        current=1,
                        total=3,
                        step="draft",
                        summary="Writing the selected article from its pinned guide and evidence.",
                    )
                result = await self._await_with_heartbeats(
                    self._run_accounted_procedure(
                        conn=conn,
                        run=run,
                        sandbox_id=sandbox_id,
                        following=following,
                        run_input=SandboxProcedureInput(
                            execution_key=execution_key,
                            canonical_url=remotes.canonical_url,
                            canonical_auth_header=remotes.canonical_auth_header,
                            canonical_branch=project.canonical_branch,
                            ephemeral_url=remotes.ephemeral_url,
                            ephemeral_auth_header=remotes.ephemeral_auth_header,
                            ephemeral_branch=run.ephemeral_branch,
                            proxy_url=proxy_url,
                            no_proxy=public_host,
                            context=procedure.sandbox_context(
                                inputs=procedure_inputs,
                                workspace=workspace_context,
                                identity=identity_context,
                                payment_card=payment_card,
                                run_id=run.id,
                                brand_files=brand_files,
                                run_files=run_files,
                            ),
                            output_path=checkpoint_path,
                            output_max_bytes=procedure.output_max_bytes,
                            interrupted_output_sink=(
                                retain_interrupted
                                if interrupted_procedure.eligible(procedure) and not team_folder
                                else None
                            ),
                            # Card runs keep no agent narration, as they keep no rollouts.
                            progress_sink=None
                            if payment_card or team_folder
                            else self._progress_sink(run_id),
                            project_revision=procedure_project_revision(
                                run, procedure, content_source
                            ),
                            result_kind=procedure.result_kind,
                            run_tools_url=run_tools_url,
                            run_tools_grant=run_tools_grant,
                            intel_input=intel_input,
                            intel_url=intel_url,
                            intel_grant=intel_grant,
                            workspace_archive=workspace_archive,
                            workspace_evidence=workspace_evidence,
                            workspace_references=tuple(reference_archives),
                            browser=procedure.sandbox.browser,
                            studio=procedure.sandbox.studio,
                            isolated=runtime_profile.isolated,
                            api_url=(
                                f"{self._settings.switchboard_public_url.rstrip('/')}/internal/"
                                f"codex-api/{run_id}/v1"
                            ),
                            timeout_seconds=procedure.sandbox.timeout_seconds,
                            redact=redact,
                            rollout_sink=None
                            if payment_card
                            else self._rollout_sink(
                                run_id=run_id,
                                generation=run.generation,
                                execution_key=execution_key,
                                stage="codex_procedure",
                                sandbox_id=sandbox_id,
                            ),
                        ),
                    ),
                    details={"sandbox_id": sandbox_id, "stage": "codex_procedure"},
                    procedure_run=run,
                )
                if await self._sandboxes.is_running(sandbox_id):
                    raise RuntimeError("E2B procedure sandbox still exists after explicit kill")
                checkpoint = (
                    await self._storage.read_procedure_checkpoint(
                        repo_id=project.state_repo_id,
                        revision=result.ephemeral_commit_sha,
                        path=checkpoint_path,
                        binary=procedure.binary_output,
                    )
                    if procedure.result_kind == PROJECT_ARTIFACT_RESULT or repository_delivery
                    else await self._storage.read_ephemeral_artifact(
                        repo_id=project.state_repo_id,
                        branch=run.ephemeral_branch,
                        path=checkpoint_path,
                    )
                )
                diagram_validation = {}
                checkpoint_revision = result.ephemeral_commit_sha
                if procedure.result_kind == PROJECT_ARTIFACT_RESULT:
                    checkpoint, checkpoint_revision = await self._settled_procedure_checkpoint(
                        run=run,
                        project=project,
                        procedure=procedure,
                        content=checkpoint,
                        revision=checkpoint_revision,
                    )
                    if procedure.output_validator in REVIEWED_DIAGRAM_VALIDATORS:
                        diagram_validation = {
                            "diagram_validation": await self._await_with_heartbeats(
                                self._sandboxes.validate_diagram(
                                    content=checkpoint,
                                    run_id=str(run_id),
                                    revision=result.ephemeral_commit_sha,
                                ),
                                details={"stage": "diagram_validation"},
                                procedure_run=run,
                            )
                        }
                        if result.diagram_review:
                            if (
                                result.diagram_review.get("source_sha256")
                                != (diagram_validation["diagram_validation"]["source_sha256"])
                            ):
                                raise RuntimeError("Diagram changed after its visual inspection")
                            diagram_validation["diagram_inspection"] = result.diagram_review
                else:
                    manifest = validate_procedure_pull_request(checkpoint, spec=procedure)
                    from tin_lite import content_repository_delivery

                    if content_repository_delivery.adapts(run):
                        source = await content_repository_delivery.saved_source(self._db, run_id)
                        content_repository_delivery.validate_patch(manifest, source)
                if procedure.identity.enabled:
                    await self._reject_identity_leak(run_id=run_id, content=checkpoint)
                    await self._reject_card_leak(
                        run_id=run_id, procedure=procedure, content=checkpoint
                    )
                assets, dropped_assets = (
                    await self._procedure_assets(
                        run, project, procedure, checkpoint_revision, checkpoint
                    )
                    if procedure.result_kind == PROJECT_ARTIFACT_RESULT
                    else ((), [])
                )
                await self._complete_procedure_persist(
                    conn=conn,
                    run_id=run_id,
                    execution_key=execution_key,
                    ephemeral_branch=run.ephemeral_branch,
                    sandbox_id=sandbox_id,
                    result={
                        **for_team,
                        **({"dropped_assets": dropped_assets} if dropped_assets else {}),
                        "checkpoint_path": checkpoint_path,
                        "result_kind": procedure.result_kind,
                        "ephemeral_commit_sha": checkpoint_revision,
                        **diagram_validation,
                        **(
                            {
                                "checkpoint": OutputCheckpoint.create(
                                    run=run,
                                    revision=checkpoint_revision,
                                    path=checkpoint_path,
                                    media_type=procedure.output_media_type or "text/markdown",
                                    content=checkpoint,
                                    companions=await self._procedure_companions(
                                        run, project, procedure, checkpoint_revision
                                    ),
                                    assets=assets,
                                ).to_dict()
                            }
                            if procedure.result_kind == PROJECT_ARTIFACT_RESULT
                            else {}
                        ),
                        "summary": weekly_update_files.WRITER_SUMMARY
                        if team_folder
                        else result.summary,
                        "message": "" if team_folder else result.message,
                        "sandbox_killed": True,
                    },
                )
            except ProcedureDetached:
                # This worker is stopping; the procedure runs on in its sandbox. Temporal retries
                # this activity on the next worker, which follows the same paid attempt.
                raise ApplicationError(
                    "Tin is restarting; the running procedure continues on the next worker.",
                    type="ProcedureDetached",
                ) from None
            except BaseException as exc:
                if following and _cancelled_by_tin(exc):
                    # A follower Temporal gave up on (a missed heartbeat while the new worker
                    # was busy starting, or a second restart) is not the procedure ending: it
                    # runs on, and the next attempt follows it again. Staging 2026-12-09 lost a
                    # running post this way when the cleanup below killed its sandbox.
                    raise ApplicationError(
                        "Tin is restarting; the running procedure continues on the next worker.",
                        type="ProcedureDetached",
                    ) from None
                if sandbox_id is not None:
                    with suppress(Exception):
                        await self._sandboxes.kill(sandbox_id)
                failed_attempt = await self._db.get_effect(attempt_key(run_id), conn=conn)
                reported_failure = exc
                if failed_attempt is not None and (failed_attempt.result or {}).get("outcome") in {
                    "failed",
                    "cancelled",
                    "timed_out",
                    "unconfirmed",
                }:
                    reported_failure = attempt_failure(failed_attempt.result or {})
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(reported_failure),
                )
                raise

    async def _cleanup_persisted_procedure(self, conn, run_id: UUID, execution_key: str) -> None:
        run = await self._require_run(run_id)
        if run.sandbox_id is not None:
            await self._sandboxes.kill(run.sandbox_id)
            await self._db.add_activity(
                conn=conn,
                run_id=run_id,
                event_type="sandbox_killed",
                details={"stage": "codex_procedure"},
                dedupe_key=f"{execution_key}:sandbox_killed",
            )

    async def _complete_procedure_persist(
        self,
        *,
        conn,
        run_id: UUID,
        execution_key: str,
        ephemeral_branch: str,
        sandbox_id: str | None,
        result: dict,
    ) -> None:
        from tin_lite import content_draft
        from tin_lite.content_editorial_judgment import validate_pair

        # Keep classification with retained checkpoints as well as canonical output.
        # Applying/keeping a saved assessment must never make it look like an article.
        run = await self._require_run(run_id)
        if str(run.workflow_id) == "00000000-0000-4000-8000-000000000031":
            prepared = await self._db.get_effect(content_draft.receipt_key(run_id))
            context = prepared.result if prepared and prepared.status == "completed" else {}
            if (context or {}).get("output_validator") == content_draft.EDITORIAL_VALIDATOR:
                checkpoint = OutputCheckpoint.load(result["checkpoint"], run=run)
                project = await self._require_project(run.project_id)
                article = await self._storage.read_procedure_checkpoint(
                    repo_id=project.state_repo_id,
                    revision=checkpoint.ephemeral_commit_sha,
                    path=checkpoint.artifact_path,
                )
                notes = await self._storage.read_procedure_checkpoint(
                    repo_id=project.state_repo_id,
                    revision=checkpoint.ephemeral_commit_sha,
                    path=content_draft.notes_path(checkpoint.artifact_path),
                )
                result = {**result, "content_editorial": validate_pair(article, notes, context)}
        await self._db.complete_procedure_persist(
            conn,
            execution_key=execution_key,
            run_id=run_id,
            result={"ephemeral_branch": ephemeral_branch, **result},
            sandbox_killed=sandbox_id is not None,
        )

    @activity.defn(name="merge_codex_procedure_pull_request")
    async def merge_codex_procedure_pull_request(self, run_id_text: str) -> dict:
        """Merge a blog post's pull request when its saved input asks for the default branch
        (blog_publish). Any other procedure does nothing here."""
        from tin_lite import blog_publish
        from tin_lite.catalog import BLOG_POST_KEY

        run = await self._require_run(UUID(run_id_text))
        if not blog_publish.asked(run) or self._integrations is None:
            return {"outcome": "off"}
        key = await self._db.pool.fetchval(
            "SELECT key FROM workflows WHERE id = $1", run.workflow_id
        )
        if key != BLOG_POST_KEY:
            return {"outcome": "off"}
        result = await self._await_with_heartbeats(
            blog_publish.publish(
                database=self._db,
                storage=self._storage,
                integrations=self._integrations,
                run=run,
            ),
            details={"stage": "blog_post_merge"},
        )
        outcome = {"outcome": (result or {}).get("status") or "no_pull_request"}
        if (result or {}).get("status") == "merged":
            # A merged news post is live within minutes: ask Google to index it (blog_indexing).
            from tin_lite import blog_indexing
            from tin_lite.content_repository_delivery import saved_manifest

            try:
                manifest = await saved_manifest(self._db, self._storage, run) or {}
            except Exception:  # noqa: BLE001 - the post is merged; indexing is a bonus
                manifest = {}
            outcome["indexing"] = await blog_indexing.request_after_merge(
                self._db.pool, run=run, manifest=manifest
            )
        return outcome

    @activity.defn(name="announce_codex_procedure_result")
    async def announce_codex_procedure_result(self, run_id_text: str) -> dict:
        """Tell the client's Slack channel that today's blog post is drafted, once its pull
        request is open (blog_announce). Any other procedure does nothing here. Never fails
        the run: the pull request is the result."""
        try:
            return await self._announce_blog_post(UUID(run_id_text))
        except ApplicationError:
            raise  # Slack refused; Temporal tries again (intel_slack.retry_refused).
        except Exception as exc:  # noqa: BLE001 — the post is delivered either way
            logging.getLogger(__name__).warning(
                "The blog post note was not posted: %s", type(exc).__name__
            )
            return {"outcome": "error"}

    async def _announce_blog_post(self, run_id: UUID) -> dict:
        from tin_lite import blog_announce, intel_slack, intel_store
        from tin_lite.catalog import BLOG_POST_KEY
        from tin_lite.procedures import procedure_checkpoint_path

        run = await self._require_run(run_id)
        key = await self._db.pool.fetchval(
            "SELECT key FROM workflows WHERE id = $1", run.workflow_id
        )
        if key != BLOG_POST_KEY or self._integrations is None:
            return {"outcome": "off"}
        published = await self._db.get_effect(f"{run_id}:procedure_canonical_commit")
        result = (published.result or {}) if published else {}
        pull_request_url = result.get("external_url")
        if not isinstance(pull_request_url, str) or not pull_request_url:
            return {"outcome": "no_pull_request"}
        project = await self._db.get_project(run.project_id)
        manifest: dict = {}
        persisted = await self._db.get_effect(f"{run_id}:procedure_artifact_persist")
        revision = (persisted.result or {}).get("ephemeral_commit_sha") if persisted else None
        if isinstance(revision, str):
            try:
                manifest = json.loads(
                    await self._storage.read_procedure_checkpoint(
                        repo_id=project.state_repo_id,
                        revision=revision,
                        path=procedure_checkpoint_path(run_id),
                        binary=True,
                    )
                )
            except Exception as exc:  # noqa: BLE001 — the note goes out without screenshots
                logging.getLogger(__name__).warning(
                    "The blog post's result could not be read: %s", type(exc).__name__
                )
        from tin_lite import notifications_daily

        title = str(manifest.get("title") or result.get("summary") or "Today's blog post")
        if await notifications_daily.hold_blog_post(
            self._db, run_id=run_id, project_id=run.project_id, title=title
        ):
            # Already live: the project's next daily post lists it, in place of a note now.
            return {"outcome": "daily_post"}
        setup = await intel_store.client_setup(self._db.pool, run.project_id)
        channel = (setup or {}).get("slack_channel_id")
        poster = getattr(self._settings, "intel_host_project_id", None)
        if (setup or {}).get("slack_via_client"):
            poster = run.project_id
        if poster is None or not channel:
            return {"outcome": "no_destination"}
        base = self._settings.switchboard_public_url.rstrip("/")
        images = [
            (name, f"{base}/api/procedure-screenshots/{token}.png")
            for name, token in await blog_announce.keep(
                self._db.pool,
                run_id=run_id,
                project_id=run.project_id,
                shots=blog_announce.screenshots(manifest),
            )
        ]
        preview = None
        repository, number = result.get("repository"), result.get("pull_request_number")
        if isinstance(repository, str) and type(number) is int:
            # A site's host posts its preview a little after the pull request opens.
            for _attempt in range(blog_announce.PREVIEW_TRIES):
                try:
                    preview = blog_announce.preview_url(
                        await self._integrations.github_pull_request_comments(
                            project_id=run.project_id, repository=repository, number=number
                        )
                    )
                except Exception:  # noqa: BLE001 — no preview link is a normal outcome
                    break
                if preview:
                    break
                activity.heartbeat()
                await asyncio.sleep(blog_announce.PREVIEW_WAIT_SECONDS)
        from tin_lite import blog_publish, blog_share

        body = blog_announce.message(
            merge=await blog_publish.merge_result(self._db, run_id),
            client_name=project.name,
            title=title,
            summary=str(result.get("summary") or ""),
            pull_request_url=pull_request_url,
            preview=preview,
            images=images,
            plan=blog_share.pitches(result.get("message")),
            linkedin=blog_announce.linkedin_draft(result.get("message")),
        )
        await intel_slack.recover(self._db)
        outcome = await intel_slack.send(
            self._db,
            self._integrations.slack,
            poster_project_id=poster,
            project_id=run.project_id,
            key=f"blog:{run_id}",
            channel_id=channel,
            body=body,
        )
        intel_slack.retry_refused(outcome)
        return {"outcome": outcome, "screenshots": len(images), "preview": bool(preview)}

    @activity.defn(name="share_codex_procedure_result")
    async def share_codex_procedure_result(self, run_id_text: str) -> dict:
        """Email a live blog post's pitches from Tin's own mailbox and post the rest, X replies
        included, to Tin's channel (blog_share). Any other procedure does nothing here. Never
        fails the run: the post is delivered either way."""
        try:
            return await self._share_blog_post(UUID(run_id_text))
        except ApplicationError:
            raise  # Slack refused; Temporal tries again (intel_slack.retry_refused).
        except Exception as exc:  # noqa: BLE001 — the post is delivered either way
            logging.getLogger(__name__).warning(
                "The blog post's pitches were not handled: %s", type(exc).__name__
            )
            return {"outcome": "error"}

    async def _share_blog_post(self, run_id: UUID) -> dict:
        from tin_lite import blog_publish, blog_share, intel_slack
        from tin_lite.catalog import BLOG_POST_KEY
        from tin_lite.content_repository_delivery import saved_manifest
        from tin_lite.intel_fetch.http import PublicReader

        run = await self._require_run(run_id)
        key = await self._db.pool.fetchval(
            "SELECT key FROM workflows WHERE id = $1", run.workflow_id
        )
        if key != BLOG_POST_KEY or self._integrations is None:
            return {"outcome": "off"}
        settings = self._settings
        outreach = getattr(settings, "outreach_project_id", None)
        sender = getattr(settings, "outreach_sender", None)
        channel = getattr(settings, "outreach_slack_channel_id", None)
        if outreach is None or not sender or not channel:
            return {"outcome": "off"}
        # Tin's own email and X speak only for the clients an operator named.
        if run.project_id not in getattr(settings, "outreach_client_projects", frozenset()):
            return {"outcome": "off"}
        published = await self._db.get_effect(f"{run_id}:procedure_canonical_commit")
        result = (published.result or {}) if published else {}
        if not isinstance(result.get("external_url"), str):
            return {"outcome": "no_pull_request"}
        notes = result.get("message")
        if not any(blog_share.pitches(notes).values()):
            return {"outcome": "no_pitches"}
        manifest = await saved_manifest(self._db, self._storage, run) or {}
        merge = await blog_publish.merge_result(self._db, run_id)
        merged = bool(merge and merge.get("status") == "merged")
        async with PublicReader(user_agent=blog_share.USER_AGENT) as reader:
            plan, outcomes, url, held = await blog_share.share(
                integrations=self._integrations,
                reader=reader,
                outreach_project_id=outreach,
                sender=sender,
                run=run,
                notes=notes,
                body=manifest.get("body"),
                merged=merged,
                held_reason=(
                    f"the post wasn't merged: {merge['reason']}"
                    if merge and merge.get("reason")
                    else None
                ),
                beat=activity.heartbeat,
            )
        project = await self._db.get_project(run.project_id)
        body = blog_share.message(
            client_name=project.name,
            title=str(manifest.get("title") or "Today's blog post"),
            url=url,
            held=held,
            plan=plan,
            outcomes=outcomes,
        )
        await intel_slack.recover(self._db)
        posted = await intel_slack.send(
            self._db,
            self._integrations.slack,
            poster_project_id=outreach,
            project_id=run.project_id,
            key=f"blog-share:{run_id}",
            channel_id=channel,
            body=body,
        )
        intel_slack.retry_refused(posted)
        sent = sum(item["status"] == "sent" for items in outcomes.values() for item in items)
        return {"outcome": posted, "sent": sent, "held": bool(held)}

    @activity.defn(name="commit_codex_procedure_artifact")
    async def commit_codex_procedure_artifact(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        needs_you = await self._commit_codex_procedure_artifact(run_id)
        if needs_you:
            await self._pause_blocked_schedule(run_id, needs_you)

    async def _pause_blocked_schedule(self, run_id: UUID, message: str) -> None:
        """A run stopped by something only the founder can fix pauses its saved schedule, so
        later runs don't repeat the same no-op; Activity says what to fix. Safe to repeat."""
        run = await self._require_run(run_id)
        if run.project_workflow_id is None:
            return
        configured = await self._db.get_project_workflow(run.project_workflow_id)
        if configured is None or configured.schedule is None:
            return
        if configured.status == "active" or (
            configured.status == "paused" and configured.last_error
        ):
            from tin_lite.code_schedules import pause_for_issue

            await pause_for_issue(self, configured, configured.last_error or message)

    async def _commit_codex_procedure_artifact(self, run_id: UUID) -> str | None:
        """Publish the procedure's result; returns what the founder must fix when it says so."""
        execution_key = f"{run_id}:procedure_canonical_commit"
        operation = "procedure_canonical_commit"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                if existing.result is None:
                    raise RuntimeError("completed publication has no recorded result")
                if existing.result.get("team_output"):
                    await self._db.complete_team_output(
                        conn, run_id=run_id, execution_key=execution_key, result=existing.result
                    )
                    await self._db.release_lease(run_id)
                    return None
                run = await self._require_run(run_id)
                project = await self._require_project(run.project_id)
                await self._db.complete_procedure_publication(
                    conn,
                    run_id=run_id,
                    execution_key=execution_key,
                    result=existing.result,
                    artifact_ref=(
                        f"code.storage://{project.state_repo_id}"
                        f"@{existing.result['canonical_commit_sha']}/{existing.result['artifact_path']}"
                    ),
                )
                await self._db.release_lease(run_id)
                return existing.result.get("needs_you")
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                run = await self._require_run(run_id)
                workflow_definition, procedure = await self._pinned_codex_procedure(run_id)
                project = await self._require_project(run.project_id)
                if procedure.result_kind == PROJECT_ARTIFACT_RESULT:
                    await self._publish_project_procedure(
                        conn=conn,
                        run=run,
                        project=project,
                        workflow_definition=workflow_definition,
                        procedure=procedure,
                        execution_key=execution_key,
                        existing=existing,
                    )
                    return
                self._require_active_lease(run)
                if run.lease_owner is None or run.sandbox_id is None:
                    raise RuntimeError("procedure run lease tuple is incomplete")
                if not await self._db.validate_lease(
                    project_id=run.project_id,
                    thread_id=run.thread_id,
                    generation=run.generation,
                    lease_owner=run.lease_owner,
                    fencing_token=run.fencing_token,
                    sandbox_id=run.sandbox_id,
                ):
                    raise StaleGenerationError("procedure lease no longer owns the session")
                if run.ephemeral_branch is None or run.expected_head_sha is None:
                    raise RuntimeError("procedure run is missing its branch metadata")
                checkpoint_path = (
                    procedure.output_path
                    if procedure.result_kind == PROJECT_ARTIFACT_RESULT
                    else procedure_checkpoint_path(run_id)
                )
                if checkpoint_path is None:
                    raise RuntimeError("procedure result has no checkpoint path")
                from tin_lite import content_repository_delivery

                website_repairs = content_repository_delivery.repairs_site(run)
                analytics_run = content_repository_delivery.installs_analytics(run)
                immutable_checkpoint = (
                    website_repairs or analytics_run or content_repository_delivery.adapts(run)
                )
                checkpoint = (
                    b""
                    if immutable_checkpoint
                    else await self._storage.read_ephemeral_artifact(
                        repo_id=project.state_repo_id,
                        branch=run.ephemeral_branch,
                        path=checkpoint_path,
                    )
                )
                persisted = await self._db.get_effect(f"{run_id}:procedure_artifact_persist")
                if persisted is None or persisted.status != "completed" or persisted.result is None:
                    raise RuntimeError("procedure artifact persist step has not completed")
                if immutable_checkpoint:
                    revision = persisted.result.get("ephemeral_commit_sha")
                    if not isinstance(revision, str):
                        raise ValueError("The repository procedure has no immutable checkpoint")
                    checkpoint = await self._storage.read_procedure_checkpoint(
                        repo_id=project.state_repo_id,
                        revision=revision,
                        path=checkpoint_path,
                    )
                external_result: dict[str, object] = {}
                if procedure.result_kind == GITHUB_PULL_REQUEST_RESULT:
                    if self._integrations is None:
                        raise RuntimeError("GitHub procedure delivery is unavailable")
                    manifest = validate_procedure_pull_request(checkpoint, spec=procedure)
                    technical, expected_binding = None, None
                    copy_proof = None
                    if content_repository_delivery.adapts(run):
                        source = await content_repository_delivery.saved_source(self._db, run_id)
                        copy_proof = content_repository_delivery.validate_patch(manifest, source)
                        expected_binding = content_repository_delivery.binding_from(source)
                    if website_repairs:
                        from tin_lite import technical_fix
                        from tin_lite.technical_fix_execution import (
                            TechnicalFixExecution,
                            binding_from,
                            prepared_result,
                        )

                        technical = await prepared_result(self._db, run_id)
                        expected_binding = binding_from(technical)
                        execution = TechnicalFixExecution(
                            database=self._db,
                            storage=self._storage,
                            integrations=self._integrations,
                        )
                        delivered = await self._db.get_integration_call_receipt(
                            f"{run_id}:procedure_pull_request"
                        )
                        if delivered and delivered.status == "completed":
                            # A delivered PR stays recoverable when the website later changes.
                            technical_fix.validate_manifest(manifest, technical)
                        else:
                            await execution.validate_delivery(run, manifest, technical)
                    analytics_files, analytics_problems = None, []
                    if analytics_run:
                        from tin_lite import website_change_analytics

                        analytics_source = await content_repository_delivery.saved_source(
                            self._db, run_id
                        )
                        expected_binding = content_repository_delivery.binding_from(
                            analytics_source
                        )
                        analytics_reporter = await website_change_analytics.prepared_reporter(
                            self._db, run_id
                        )
                        # Held to the approved pieces; the reporter copy gets its exact bytes.
                        (
                            analytics_files,
                            analytics_problems,
                            _added,
                        ) = await website_change_analytics.checked_files(
                            self._integrations, run, analytics_source, manifest, analytics_reporter
                        )
                    pull_request = None
                    no_change = manifest.get("outcome") == "no_change" and (
                        technical is not None or procedure.allow_no_change
                    )
                    target = (
                        None
                        if expected_binding
                        else await self._procedure_target_repository(run, procedure)
                    )
                    if not no_change:
                        pull_request = await self._integrations.github_create_pull_request(
                            project_id=run.project_id,
                            execution_key=f"{run_id}:procedure_pull_request",
                            title=str(manifest["title"]),
                            body=str(manifest["body"]),
                            files=tuple(
                                GitHubFileChange(
                                    path=item["path"],
                                    content=item["content"],
                                    encoding=item.get("encoding", "utf-8"),
                                )
                                for item in (
                                    manifest["files"]
                                    if analytics_files is None
                                    else analytics_files
                                )
                            ),
                            base_branch=str(manifest["default_branch"]),
                            expected_base_sha=str(manifest["head_sha"]),
                            run_id=run_id,
                            **({"expected_binding": expected_binding} if expected_binding else {}),
                            **({"repository": target} if target else {}),
                            **({"allow_unrelated_base_advance": True} if copy_proof else {}),
                        )
                    artifact_path = procedure_receipt_path(spec=procedure, run_id=run_id)
                    if analytics_run:
                        receipt = website_change_analytics.report(
                            analytics_source,
                            manifest,
                            problems=analytics_problems,
                            pull_request=pull_request,
                            reporter_at=website_change_analytics.reporter_path(
                                analytics_files or [],
                                analytics_reporter,
                                analytics_source["change"]["detail"].get("folder") or "",
                            ),
                        )
                    elif website_repairs:
                        from tin_lite import website_change_audit

                        receipt = website_change_audit.report(
                            technical,
                            await content_repository_delivery.saved_source(self._db, run_id),
                            reason="no_safe_patch" if no_change else None,
                            pull_request=pull_request,
                        )
                    elif technical is not None:
                        receipt = technical_fix.report(
                            technical,
                            reason="no_safe_patch" if no_change else None,
                            pull_request=pull_request,
                        )
                    else:
                        receipt = build_procedure_pull_request_receipt(
                            workflow_title=workflow_definition.title,
                            manifest=manifest,
                            **(
                                {
                                    "pull_request_url": pull_request.url,
                                    "pull_request_number": pull_request.number,
                                    "pull_request_branch": pull_request.branch,
                                }
                                if pull_request is not None
                                else {}
                            ),
                        )
                        if copy_proof:
                            receipt += (
                                "\n## Approved source\n\n"
                                f"Tin article run: {source['source_run_id']}\n\n"
                                "The approved Markdown source is preserved exactly. This check "
                                "does not prove rendered equivalence or a successful site build. "
                                "Review the PR checks and site preview before merging.\n"
                            ).encode()
                    async with self._db.project_state_lock(conn, project.id):
                        canonical_sha, _changed = await self._storage.publish_state_document(
                            repo_id=project.state_repo_id,
                            branch=project.canonical_branch,
                            path=artifact_path,
                            content=receipt,
                            workflow_key=workflow_definition.key,
                            execution_key=execution_key,
                            run_id=str(run_id),
                        )
                    if pull_request is not None:
                        external_result = {
                            "external_url": pull_request.url,
                            "repository": pull_request.repository,
                            "pull_request_number": pull_request.number,
                            "pull_request_branch": pull_request.branch,
                            **(
                                {"public_route": copy_proof["public_route"]}
                                if copy_proof and copy_proof.get("public_route")
                                else {}
                            ),
                        }
                        await self._db.add_activity(
                            run_id=run_id,
                            event_type="codex_procedure_pull_request_opened",
                            details=external_result,
                            dedupe_key=f"{execution_key}:pull_request_opened",
                        )
                    if technical is not None:
                        external_result.update(
                            {
                                "outcome": "no_change" if no_change else "pull_request",
                                "summary": "No safe patch proposed; finding remains unresolved."
                                if no_change
                                else "The pull request for the audit's changes is open."
                                if website_repairs
                                else "Verified title-only PR ready for review.",
                                "message": receipt.decode(),
                            }
                        )
                    elif no_change:
                        needs_you = blocked_by_setup(manifest.get("title"))
                        external_result = {
                            "outcome": "no_change",
                            "repository": str(manifest["repository"]),
                            "summary": f"Needs you: {needs_you}"
                            if needs_you
                            else "No change proposed; no pull request was opened.",
                            "message": receipt.decode(),
                            **({"needs_you": needs_you} if needs_you else {}),
                        }
                        await self._db.add_activity(
                            run_id=run_id,
                            event_type="codex_procedure_no_change",
                            details={"repository": str(manifest["repository"])},
                            dedupe_key=f"{execution_key}:no_change",
                        )
                else:
                    raise RuntimeError("procedure result kind is unsupported")
                await self._db.complete_procedure_publication(
                    conn,
                    run_id=run_id,
                    execution_key=execution_key,
                    artifact_ref=f"code.storage://{project.state_repo_id}@{canonical_sha}/{artifact_path}",
                    result={
                        "canonical_commit_sha": canonical_sha,
                        "artifact_path": artifact_path,
                        "result_kind": procedure.result_kind,
                        "summary": persisted.result.get("summary"),
                        "message": persisted.result.get("message"),
                        **external_result,
                    },
                )
                await self._db.release_lease(run_id)
                return external_result.get("needs_you")
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=(
                        # A brief that measured nothing fails with its own plain reason.
                        exc.message
                        if isinstance(exc, ApplicationError)
                        and exc.type
                        in {analytics_brief.MEASURED_NOTHING, visitor_journal.MEASURED_NOTHING}
                        else str(exc)
                        if isinstance(exc, ApplicationError)
                        and exc.type in {"OutputConflictError", "PublicationPendingError"}
                        else _safe_failure(exc)
                    ),
                )
                raise

    async def _validate_procedure_publication_lease(self, run: WorkflowRun) -> None:
        self._require_active_lease(run)
        if run.lease_owner is None or run.sandbox_id is None:
            raise StaleGenerationError("procedure run lease tuple is incomplete")
        if not await self._db.validate_lease(
            project_id=run.project_id,
            thread_id=run.thread_id,
            generation=run.generation,
            lease_owner=run.lease_owner,
            fencing_token=run.fencing_token,
            sandbox_id=run.sandbox_id,
        ):
            raise StaleGenerationError("procedure lease no longer owns the session")

    async def _procedure_assets(self, run, project, procedure, revision, content):
        """The document's files: the ones it refers to that Tin can keep.

        A missing, oversized or unsafe file, a kind the workflow doesn't keep, or one that holds
        the test account's password or the run's card is left out with its reason; it never
        fails a run.
        """
        from tin_lite import page_assets

        policy = procedure.output_assets
        if policy is None or procedure.assets_folder is None:
            return (), []
        try:
            article = content.decode("utf-8")
        except UnicodeDecodeError:
            return (), []
        kept, dropped, total = [], [], 0
        for path in page_assets.referenced(article, procedure.output_path):
            if len(kept) == policy.max_files:
                dropped.append({"path": path, "reason": "the document refers to too many files"})
                continue
            try:
                raw = await self._storage.read_procedure_checkpoint(
                    repo_id=project.state_repo_id,
                    revision=revision,
                    path=path,
                    binary=page_assets.is_binary(path),
                )
            except (ValueError, OutputConflictError):
                dropped.append({"path": path, "reason": "the file is missing"})
                continue
            reason = page_assets.problem(path, raw, policy.kinds)
            if reason is None and total + len(raw) > policy.max_bytes:
                reason = "the files together are larger than their limit"
            if reason is None and procedure.identity:
                try:
                    await self._reject_identity_leak(run_id=run.id, content=raw)
                    await self._reject_card_leak(run_id=run.id, procedure=procedure, content=raw)
                except RuntimeError:
                    reason = "it contains the test account's secret or the run's card"
            if reason is not None:
                dropped.append({"path": path, "reason": reason})
                continue
            total += len(raw)
            kept.append(
                OutputCheckpoint.create(
                    run=run,
                    revision=revision,
                    path=path,
                    media_type=page_assets.media_type(path),
                    content=raw,
                )
            )
        return tuple(kept), dropped

    async def _procedure_companions(self, run, project, procedure, revision):
        from tin_lite import content_draft

        if not procedure.companion_path:
            return ()
        raw = await self._storage.read_procedure_checkpoint(
            repo_id=project.state_repo_id, revision=revision, path=procedure.companion_path
        )

        if procedure.documents:
            from tin_lite.procedure_documents import validate_document

            validate_document(raw, procedure.documents.companion_max_bytes)
            if procedure.output_validator == "brand-design-capture.v1":
                from tin_lite.brand_capture import validate_pair

                primary = await self._storage.read_procedure_checkpoint(
                    repo_id=project.state_repo_id, revision=revision, path=procedure.output_path
                )
                try:
                    await validate_pair(self._storage, project, run, primary, raw)
                except ValueError as exc:
                    # The saved pair cannot change on retry; say so once instead of thrice.
                    raise ApplicationError(
                        f"Brand capture output is invalid: {exc}",
                        type="BrandCaptureInvalid",
                        non_retryable=True,
                    ) from exc
        else:
            content_draft.validate_notes(raw, procedure.content_draft_context)
        return (
            OutputCheckpoint.create(
                run=run,
                revision=revision,
                path=procedure.companion_path,
                media_type="text/markdown",
                content=raw,
            ),
        )

    async def _publish_project_procedure(
        self, *, conn, run, project, workflow_definition, procedure, execution_key, existing
    ) -> None:
        intent = (existing.result or {}).get("publication") if existing is not None else None
        if intent is None:
            await self._validate_procedure_publication_lease(run)
        persisted = await self._db.get_effect(f"{run.id}:procedure_artifact_persist")
        if persisted is None or persisted.status != "completed" or persisted.result is None:
            raise RuntimeError("procedure artifact persist step has not completed")
        checkpoint_data = (intent or {}).get("checkpoint") or persisted.result.get("checkpoint")
        if checkpoint_data is not None:
            checkpoint = OutputCheckpoint.load(checkpoint_data, run=run)
            if checkpoint.artifact_path != procedure.output_path or checkpoint.media_type != (
                procedure.output_media_type or "text/markdown"
            ):
                raise ValueError("saved output does not match the pinned procedure contract")
            revision = checkpoint.ephemeral_commit_sha
        else:
            # Older receipts may not have an immutable identity. Freeze it in the
            # unfinished publication receipt, never overwrite the completed persist.
            if run.ephemeral_branch != f"procedures/{run.id}/{run.generation}":
                raise ValueError("saved output has no run-bound checkpoint branch")
            revision = persisted.result.get("ephemeral_commit_sha")
            if revision is None:
                revision = await self._storage.procedure_checkpoint_revision(
                    repo_id=project.state_repo_id,
                    branch=run.ephemeral_branch,
                )
            if revision is None:
                raise ValueError("saved output has no recoverable revision")
        content = await self._storage.read_procedure_checkpoint(
            repo_id=project.state_repo_id,
            revision=revision,
            path=procedure.output_path,
            binary=procedure.binary_output,
        )
        validate_procedure_artifact(
            content,
            spec=procedure,
            base=await self._procedure_artifact_base(run=run, procedure=procedure),
        )
        if procedure.identity:
            await self._reject_identity_leak(run_id=run.id, content=content)
            await self._reject_card_leak(run_id=run.id, procedure=procedure, content=content)
        if checkpoint_data is None:
            checkpoint = OutputCheckpoint.create(
                run=run,
                revision=revision,
                path=procedure.output_path,
                media_type=procedure.output_media_type or "text/markdown",
                content=content,
            )
            intent = {
                "version": 1,
                "checkpoint": checkpoint.to_dict(),
                "attempted_parent_sha": checkpoint.source_base_sha,
                "no_change": False,
            }
            await self._db.save_publication_intent(conn, execution_key=execution_key, intent=intent)
        checkpoint.validate_content(content)
        if checkpoint.companions != await self._procedure_companions(
            run, project, procedure, revision
        ):
            raise ValueError("Saved companions differ from the pinned output contract.")
        if (
            checkpoint.assets
            != (await self._procedure_assets(run, project, procedure, revision, content))[0]
        ):
            raise ValueError("Saved assets differ from the document they belong to.")
        from tin_lite import weekly_update_files

        team_folder = await weekly_update_files.team_folder_for(
            self._db, self._settings, run, workflow_definition.key
        )
        if team_folder:
            await self._publish_for_team(
                conn=conn,
                run=run,
                folder=team_folder,
                workflow_key=workflow_definition.key,
                result_kind=procedure.result_kind,
                content=content,
                execution_key=execution_key,
            )
            return
        from tin_lite import content_draft
        from tin_lite.content_editorial_judgment import (
            NO_DRAFT,
            covering_page,
            no_draft_summary,
            validate_pair,
        )

        editorial = None
        if procedure.output_validator == content_draft.EDITORIAL_VALIDATOR:
            notes = await self._storage.read_procedure_checkpoint(
                repo_id=project.state_repo_id, revision=revision, path=procedure.companion_path
            )
            editorial = validate_pair(content, notes, procedure.content_draft_context)
        if procedure.output_validator in REVIEWED_DIAGRAM_VALIDATORS:
            proof = persisted.result.get("diagram_validation") or {}
            if (
                proof.get("checker") != "tin-diagram-check.v1"
                or proof.get("source_sha256") != checkpoint.sha256
                or proof.get("revision") != revision
                or proof.get("themes") != ["light", "dark"]
            ):
                raise ValueError("Diagram publication has no matching trusted visual check")
        analytics = None
        if procedure.output_validator == analytics_brief.VALIDATOR:
            analytics = analytics_brief.read(content)
            if analytics.measured_nothing:
                # Keep the diagnostic readable on the run; a brief with no measurement is
                # never published to Files and never reported as a success.
                await self._db.retain_procedure_output(
                    conn,
                    run_id=run.id,
                    checkpoint=checkpoint.to_dict(),
                    reason="not_published",
                )
                raise ApplicationError(
                    analytics_brief.failure(analytics),
                    type=analytics_brief.MEASURED_NOTHING,
                    non_retryable=True,
                )
        visitors = None
        if procedure.output_validator == visitor_journal.VALIDATOR:
            visitors = visitor_journal.read(content)
            if visitors.measured_nothing:
                # As for an analytics brief: kept on the run, never in Files.
                await self._db.retain_procedure_output(
                    conn,
                    run_id=run.id,
                    checkpoint=checkpoint.to_dict(),
                    reason="not_published",
                )
                raise ApplicationError(
                    visitor_journal.failure(visitors),
                    type=visitor_journal.MEASURED_NOTHING,
                    non_retryable=True,
                )
        await self._db.retain_procedure_output(
            conn,
            run_id=run.id,
            checkpoint=checkpoint.to_dict(),
            reason="publication_pending",
        )

        async def save_intent(value):
            await self._db.save_publication_intent(conn, execution_key=execution_key, intent=value)

        async def validate_lease():
            await self._validate_procedure_publication_lease(run)

        try:
            async with self._db.project_state_lock(conn, project.id):
                sha, changed = await self._storage.publish_procedure_output(
                    repo_id=project.state_repo_id,
                    branch=project.canonical_branch,
                    checkpoint=checkpoint,
                    content=content,
                    execution_key=execution_key,
                    workflow_key=workflow_definition.key,
                    intent=intent,
                    legacy_attempt=existing is not None,
                    save_intent=save_intent,
                    validate_lease=validate_lease,
                )
                result = {
                    "canonical_commit_sha": sha,
                    "artifact_path": checkpoint.artifact_path,
                    "result_kind": procedure.result_kind,
                    "changed": changed,
                    "checkpoint": checkpoint.to_dict(),
                    "summary": persisted.result.get("summary"),
                    "message": persisted.result.get("message"),
                }
                if editorial:
                    result["content_editorial"] = editorial
                    if editorial["outcome"] in NO_DRAFT:
                        # The page that already covers the brief, so the plan item and the
                        # run both say where its reader is served today.
                        covered = covering_page(
                            editorial, procedure.content_draft_context.get("host")
                        )
                        if covered:
                            result["covered_by"] = covered
                        result["summary"] = no_draft_summary(
                            editorial, procedure.content_draft_context["item"], covered
                        )
                if analytics is not None and analytics_brief.summary(analytics):
                    result["summary"] = analytics_brief.summary(analytics)
                if visitors is not None:
                    result["summary"] = visitor_journal.summary(visitors)
                from tin_lite import run_summaries

                summarized = run_summaries.from_output(
                    procedure.output_validator, content, run.input
                )
                if summarized is not None:
                    result["run_summary"] = summarized
                if procedure.review_revision_context is not None:
                    from tin_lite.article_review import change_summary

                    revision_notes = await self._storage.read_procedure_checkpoint(
                        repo_id=project.state_repo_id,
                        revision=revision,
                        path=procedure.companion_path,
                    )
                    result["review_change_summary"] = change_summary(revision_notes)
                await self._db.complete_procedure_publication(
                    conn,
                    run_id=run.id,
                    execution_key=execution_key,
                    result=result,
                    artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{checkpoint.artifact_path}",
                )
        except (OutputConflictError, PublicationPendingError) as exc:
            conflict = isinstance(exc, OutputConflictError)
            await self._db.retain_procedure_output(
                conn,
                run_id=run.id,
                checkpoint=checkpoint.to_dict(),
                reason="output_conflict" if conflict else "reconciliation_pending",
            )
            reason = (
                "Your result was saved, but this file changed before publication. "
                "The current file was left untouched."
                if conflict
                else "Your result was saved. Publication has not yet been confirmed."
            )
            raise ApplicationError(reason, type=type(exc).__name__, non_retryable=conflict) from exc
        await self._db.release_lease(run.id)
        if visitors is not None:
            from tin_lite import visitor_people

            # The people who told the product who they are, into People. Idempotent, and
            # never fails the run that published the report.
            await visitor_people.record(database=self._db, run=run, content=content)
        if procedure.output_validator == "feedback-fix-plan.v1":
            from tin_lite import website_change_feedback

            # The copy fix waits for the founder in Decisions; approving it starts
            # website.change. Never fails the run that paid for the plan.
            await website_change_feedback.record(
                database=self._db,
                storage=self._storage,
                integrations=self._integrations,
                run=run,
                revision=sha,
            )

    async def _publish_for_team(
        self, *, conn, run, folder, workflow_key, result_kind, content, execution_key
    ) -> None:
        """Commit a weekly update's written document to the working files in the team project;
        nothing is committed to the run's own project."""
        from tin_lite import weekly_update_files

        team = await weekly_update_files.project_of(self._db, folder)
        path = weekly_update_files.writer_path(folder, run.id)
        async with self._db.project_state_lock(conn, team.id):
            await self._validate_procedure_publication_lease(run)
            # Safe to repeat: the same document at the same path is not written twice.
            sha, changed = await self._storage.publish_state_document(
                repo_id=team.state_repo_id,
                branch=team.canonical_branch,
                path=path,
                content=content,
                workflow_key=workflow_key,
                execution_key=execution_key,
                run_id=str(run.id),
            )
        await self._db.complete_team_output(
            conn,
            run_id=run.id,
            execution_key=execution_key,
            result={
                "team_output": {"project_id": str(team.id), "path": path, "revision": sha},
                "result_kind": result_kind,
                "changed": changed,
            },
        )
        await self._db.release_lease(run.id)

    @activity.defn(name="request_codex_procedure_review")
    async def request_codex_procedure_review(self, run_id_text: str) -> bool:
        run_id = UUID(run_id_text)
        canonical = await self._db.get_effect(f"{run_id}:procedure_canonical_commit")
        if canonical is None or canonical.status != "completed" or canonical.result is None:
            raise RuntimeError("procedure canonical commit step has not completed")
        run = await self._require_run(run_id)
        from tin_lite.content_editorial_judgment import no_draft

        if no_draft(canonical.result):
            # Only the new, validated no-copy publication takes this branch. The pinned
            # review requirement and all historical article approvals stay unchanged.
            return False
        if canonical.result.get("team_output"):
            return False  # The weekly update that started this writer is what gets reviewed.
        workflow_definition = await self._db.get_workflow(run.workflow_id)
        if workflow_definition is None:
            raise RuntimeError("procedure workflow definition is unavailable")
        project = await self._require_project(run.project_id)
        sha = str(canonical.result["canonical_commit_sha"])
        path = str(canonical.result["artifact_path"])
        artifact_ref = f"code.storage://{project.state_repo_id}@{sha}/{path}"
        from tin_lite.content_delivery import ContentDelivery

        delivery = await ContentDelivery(database=self._db, storage=self._storage).status(run)
        artifact_title = lede = None
        if path.casefold().endswith((".md", ".markdown")):
            # A document's own heading names it better than its file name, and its first
            # paragraph says what the reviewer is about to read.
            from tin_lite.content_delivery import display_title, review_line

            raw = await self._storage.read_canonical_artifact(
                repo_id=project.state_repo_id, commit_sha=sha, path=path
            )
            artifact_title, lede = display_title(raw), review_line(raw)
            from tin_lite.page_assets import attachments_line

            attachments = attachments_line(
                canonical.result.get("checkpoint"), raw.decode("utf-8", errors="replace")
            )
        else:
            attachments = None
        destination = (
            f"Approval opens an unmerged GitHub PR in {delivery['repository']}"
            + ("." if delivery.get("system_run_id") else f" at {delivery['path']}.")
            if delivery and delivery.get("approval_label")
            else ""
        )
        summary = f"{workflow_definition.title} is ready for your review. {destination}".strip()
        if str(run.workflow_id) == "00000000-0000-4000-8000-000000000031":
            # An answer page or a page refresh says what its approval does.
            from tin_lite import content_draft

            prepared = await self._db.get_effect(content_draft.receipt_key(run_id))
            kind = content_draft.context_kind(prepared.result if prepared else None)
            if kind != content_draft.ARTICLE:
                summary = content_draft.KIND_REVIEW[kind]
        required = await self._db.request_human_review(
            run_id=run_id,
            canonical_commit_sha=sha,
            artifact_ref=artifact_ref,
            artifact_path=path,
            artifact_title=artifact_title,
            summary=summary,
            explanation=" ".join(part for part in (lede, attachments, destination) if part),
        )
        if required:
            from tin_lite.organic_content import project_review_progress

            await project_review_progress(self._db, run)
        return required

    @activity.defn(name="record_codex_procedure_approval")
    async def record_codex_procedure_approval(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        run = await self._require_run(run_id)
        from tin_lite.reviewed_documents import ReviewedDocuments, document_spec

        if await document_spec(self._db, self._storage, run):
            await ReviewedDocuments(database=self._db, storage=self._storage).apply(run_id)
        workflow_definition = await self._db.get_workflow(run.workflow_id)
        if workflow_definition is None:
            raise RuntimeError("procedure workflow definition is unavailable")
        await self._db.record_human_review(
            run_id=run_id,
            decision="approved",
            summary=f"You approved {workflow_definition.title}.",
        )

    @activity.defn(name="receive_workflow_revision")
    async def receive_workflow_revision(self, payload: dict[str, str]) -> dict:
        async with self._db.pool.acquire() as conn, conn.transaction():
            command = await conn.fetchrow(
                "SELECT * FROM workflow_review_commands WHERE id=$1 AND coordinator_run_id=$2 "
                "AND action='revise' FOR UPDATE",
                UUID(payload["command_id"]),
                UUID(payload["run_id"]),
            )
            if not command:
                raise ApplicationError(
                    "Revision command does not belong to this run.", non_retryable=True
                )
            successor = await conn.fetchrow(
                "SELECT id, temporal_workflow_id, status FROM workflow_runs WHERE id=$1",
                command["successor_run_id"],
            )
            await conn.execute(
                "UPDATE workflow_review_commands SET dispatch_state='received', received_at=now() "
                "WHERE id=$1",
                command["id"],
            )
            return {
                "run_id": str(successor["id"]),
                "temporal_workflow_id": successor["temporal_workflow_id"],
                "stopped": successor["status"] == "stopped",
            }

    @activity.defn(name="project_codex_procedure_result")
    async def project_codex_procedure_result(self, run_id_text: str) -> None:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:procedure_projection"
        operation = "procedure_projection"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                run = await self._require_run(run_id)
                if run.status is not RunStatus.SUCCEEDED:
                    return
                # Reconcile completed projection facts without reviving a terminal
                # failure or reinterpreting a waiting review gate.
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                canonical = await self._db.get_effect(f"{run_id}:procedure_canonical_commit")
                if canonical is None or canonical.status != "completed" or canonical.result is None:
                    raise RuntimeError("procedure canonical commit step has not completed")
                if canonical.result.get("team_output"):
                    from tin_lite.weekly_update_files import WRITER_SUMMARY

                    await self._db.complete_procedure_projection(
                        conn,
                        run_id=run_id,
                        execution_key=execution_key,
                        canonical_commit_sha=None,
                        artifact_ref=None,
                        artifact_path=None,
                        details={},
                        summary=WRITER_SUMMARY,
                    )
                    return
                sha = str(canonical.result["canonical_commit_sha"])
                path = str(canonical.result["artifact_path"])
                run = await self._require_run(run_id)
                project = await self._require_project(run.project_id)
                from tin_lite.reviewed_documents import document_spec

                if await document_spec(self._db, self._storage, run):
                    applied = await self._db.get_effect(f"{run.id}:procedure_document_apply")
                    if not applied or applied.status != "completed":
                        raise RuntimeError("The approved project documents have not been applied")
                    from tin_lite.capture_revisions import latest_revision

                    # A pair the founder's agent revised finishes on the revision approved.
                    if revised := await latest_revision(self._db, run.id):
                        sha = revised["revision"]
                artifact_ref = f"code.storage://{project.state_repo_id}@{sha}/{path}"
                if path == MEMORY_INDEX_PATH:
                    # A section-owning procedure rewrote project memory; Luna and the memory
                    # endpoint read only the Postgres projection, so refresh it here.
                    memory_index = await self._storage.read_canonical_artifact(
                        repo_id=project.state_repo_id,
                        commit_sha=sha,
                        path=path,
                    )
                    validate_memory_index(memory_index, sources=[])
                    await self._db.refresh_project_memory_projection(
                        project_id=project.id,
                        canonical_commit_sha=sha,
                        artifact_path=path,
                        memory_index=memory_index.decode("utf-8"),
                    )
                    await self._db.add_activity(
                        run_id=run_id,
                        event_type="project_memory_updated",
                        details={"artifact_ref": artifact_ref},
                        summary="Project memory was updated.",
                        audience="product",
                        dedupe_key=f"{execution_key}:project_memory_updated",
                    )
                summary = canonical.result.get("summary")
                details: dict[str, object] = {"artifact_ref": artifact_ref}
                external_url = canonical.result.get("external_url")
                if isinstance(external_url, str) and external_url.startswith("https://"):
                    details["external_url"] = external_url
                repository = canonical.result.get("repository")
                if isinstance(repository, str):
                    details["repository"] = repository
                await self._db.complete_procedure_projection(
                    conn,
                    run_id=run_id,
                    execution_key=execution_key,
                    canonical_commit_sha=sha,
                    artifact_ref=artifact_ref,
                    artifact_path=path,
                    details=details,
                    summary=(
                        str(summary)[:1000]
                        if isinstance(summary, str) and summary.strip()
                        else "The procedure result is ready."
                    ),
                )
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    @activity.defn(name="project_codex_procedure_failure")
    async def project_codex_procedure_failure(self, payload: dict[str, str]) -> None:
        await self.project_procedure_failure(payload)

    async def project_procedure_failure(
        self, payload: dict[str, str], *, prefer_payload: bool = False
    ) -> None:
        """`prefer_payload`: a code workflow already chose Tin's sentence for its failed
        receipt; otherwise the first failed procedure receipt names the cause."""
        run_id = UUID(payload["run_id"])
        run = await self._db.get_run(run_id)
        failed_payload = payload
        for step in (
            ()
            if prefer_payload
            else (
                "procedure_sandbox_create",
                "procedure_artifact_persist",
                "procedure_canonical_commit",
                "procedure_projection",
            )
        ):
            receipt = await self._db.get_effect(f"{run_id}:{step}")
            if receipt is not None and receipt.status == "failed" and receipt.error_message:
                # The receipt keeps the raw text for operators; the founder reads Tin's words.
                stored = receipt_failure(receipt.error_message)
                if stored is not None:
                    failed_payload = {
                        **failure_payload(stored, receipt.error_message),
                        "run_id": str(run_id),
                    }
                break
        reason = await self._fail_run(run_id, failed_payload, default="Codex procedure failed")
        await self._db.finalize_pending_test_identity(
            run_id=run_id,
            status="failed",
            note=f"The run failed before the account was proven: {reason}",
        )
        await self._db.release_lease(run_id)
        if run is not None and run.sandbox_id is not None:
            await self._sandboxes.kill(run.sandbox_id)

    @activity.defn(name="deliver_content_draft")
    async def deliver_content_draft(self, run_id_text: str) -> None:
        from tin_lite import content_repository_delivery
        from tin_lite.content_delivery import AdaptationRefused, ContentDelivery

        run = await self._require_run(UUID(run_id_text))
        if content_repository_delivery.applies_plan(run):
            # A planned patch's run merged or left its pull request while it applied the plan.
            return
        if content_repository_delivery.installs_analytics(run):
            if run.status == RunStatus.SUCCEEDED:
                from tin_lite import website_change_analytics

                # Tin merges the approved analytics change once the required checks pass, when
                # the patch holds only its pieces; anything else stays open for the founder.
                await self._await_with_heartbeats(
                    website_change_analytics.publish(
                        database=self._db,
                        storage=self._storage,
                        integrations=self._integrations,
                        run=run,
                    ),
                    details={"stage": "website_change_merge"},
                )
            return
        if content_repository_delivery.repairs_site(run):
            if run.status == RunStatus.SUCCEEDED:
                from tin_lite import website_change_audit

                # Tin merges the audit's approved changes once the required checks pass,
                # then checks the live site; anything else stays open for the founder.
                await self._await_with_heartbeats(
                    website_change_audit.publish(
                        database=self._db,
                        storage=self._storage,
                        integrations=self._integrations,
                        run=run,
                    ),
                    details={"stage": "website_change_merge"},
                )
            return
        if content_repository_delivery.adapts(run):
            if run.status == RunStatus.SUCCEEDED:
                # The procedure already opened its PR. When the page's approval asked to
                # commit to main, Tin merges a page-only PR once GitHub calls it clean; a
                # website.change run merges a pre-approved change the same way.
                await self._await_with_heartbeats(
                    content_repository_delivery.publish_after_pull_request(
                        database=self._db,
                        storage=self._storage,
                        integrations=self._integrations,
                        run=run,
                    ),
                    details={"stage": "content_delivery_merge"},
                )
                return
            # Only the member-requested retry operation reconciles a terminal failed attempt.
            await self._await_with_heartbeats(
                content_repository_delivery.recover_delivery(
                    database=self._db,
                    storage=self._storage,
                    integrations=self._integrations,
                    run=run,
                ),
                details={"stage": "content_delivery_recovery"},
            )
            return
        delivery = ContentDelivery(
            database=self._db, storage=self._storage, integrations=self._integrations
        )
        runtime = SimpleNamespace(
            database=self._db,
            storage=self._storage,
            integrations=self._integrations,
            temporal=self._temporal,
        )

        async def start_adaptation(source_run, intent):
            return await content_repository_delivery.start_approved_adaptation(
                runtime=runtime, settings=self._settings, run=source_run, intent=intent
            )

        # An adapted page starts its one website.change run; any other approved document
        # goes to the Markdown publisher. Each path returns at once for the other's intent.
        try:
            await self._await_with_heartbeats(
                delivery.adapt(UUID(run_id_text), start=start_adaptation),
                details={"stage": "content_adaptation"},
            )
        except AdaptationRefused as exc:
            # Recorded on the page's delivery; only the founder's retry can change it.
            raise ApplicationError(str(exc), type="AdaptationRefused", non_retryable=True) from exc
        await self._await_with_heartbeats(
            delivery.deliver(UUID(run_id_text)),
            details={"stage": "content_delivery"},
        )

    @activity.defn(name="run_project_task_turn")
    async def run_project_task_turn(self, payload: dict[str, str]) -> str:
        run_id = UUID(str(payload["run_id"]))
        turn_number = int(payload["turn_number"])
        execution_key = f"{run_id}:task_turn:{turn_number}"
        operation = "project_task_turn"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                if existing.result is None:
                    raise RuntimeError("completed task turn has no result")
                return str(existing.result["outcome"])
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            sandbox_id: str | None = None
            try:
                legacy_turn = (
                    existing is not None and (existing.result or {}).get("runner") != "task-api-v1"
                )
                if existing is None:
                    # A failed preflight is not an old OAuth receipt on retry.
                    await self._db.save_effect_progress(
                        conn, execution_key=execution_key, result={"runner": "task-api-v1"}
                    )
                run = await self._require_run(run_id)
                if run.executor != PROJECT_TASK_WORKFLOW_NAME:
                    raise RuntimeError("run is not a project task")
                if run.task_turn_number >= turn_number:
                    raise RuntimeError("task turn projection exists without a completed receipt")
                from tin_lite import codex_api, task_api
                from tin_lite.procedures import SandboxProfile

                if run.task_control in {"pause", "stop"}:
                    outcome = "paused" if run.task_control == "pause" else "stopped"
                    if outcome == "paused":
                        # Pin before counting this compute-free turn, which a resumed turn
                        # would otherwise read as a pre-API task that keeps pooled OAuth.
                        await task_api.auth_contract(
                            self._db, conn, run, self._settings, legacy_turn=legacy_turn
                        )
                    await self._db.project_task_outcome(
                        run_id=run_id,
                        outcome=outcome,
                        summary="Saved the current task checkpoint.",
                        message=(
                            "The task is paused at a saved checkpoint."
                            if outcome == "paused"
                            else "The task was stopped. No changes were applied."
                        ),
                        execution_key=execution_key,
                    )
                    await self._db.complete_effect(
                        conn, execution_key=execution_key, result={"outcome": outcome}
                    )
                    return outcome

                auth = await task_api.auth_contract(
                    self._db, conn, run, self._settings, legacy_turn=legacy_turn
                )
                codex_api.execution_profile(
                    SandboxProfile(timeout_seconds=self._settings.sandbox_timeout_seconds), auth
                )
                recovered = await task_api.recovered_turn(self._db, conn, run, turn_number)

                project = await self._require_project(run.project_id)
                expected_head_sha = run.expected_head_sha
                if expected_head_sha is None:
                    repo = await self._storage.get_repo(project.state_repo_id)
                    expected_head_sha = await self._storage.head_sha(repo, project.canonical_branch)
                if expected_head_sha is None:
                    raise RuntimeError("project state repository has no canonical head")
                ephemeral_branch = run.ephemeral_branch or f"tasks/{run.id}/{run.generation}"
                if recovered is None:
                    sandbox_id = await self._sandboxes.create(
                        execution_key=f"{execution_key}:sandbox_create",
                        run_id=str(run_id),
                        **(
                            {
                                "profile": codex_api.execution_profile(
                                    SandboxProfile(
                                        timeout_seconds=self._settings.sandbox_timeout_seconds
                                    ),
                                    auth,
                                )
                            }
                        ),
                    )
                    run = await self._db.attach_sandbox(
                        run_id=run_id,
                        sandbox_id=sandbox_id,
                        lease_owner=f"{run_id}:project_task",
                        expected_head_sha=expected_head_sha,
                        ephemeral_branch=ephemeral_branch,
                        require_active=True,
                    )
                    await self._db.set_task_running(run_id=run_id, sandbox_id=sandbox_id)
                remotes = self._storage.sandbox_remotes(
                    repo_id=project.state_repo_id,
                    branch=ephemeral_branch,
                    subject=f"run:{run.id}:turn:{turn_number}",
                )
                public_host = urlsplit(self._settings.switchboard_public_url).hostname
                if not public_host:
                    raise RuntimeError("TIN_LITE_PUBLIC_URL must include a hostname")
                proxy_url = (
                    self._settings.forward_proxy_url.get_secret_value()
                    if self._settings.forward_proxy_url
                    else None
                )
                if public_host not in {"127.0.0.1", "localhost"} and proxy_url is None:
                    raise RuntimeError("TIN_LITE_PROXY_URL is required outside local development")
                entries = await self._db.list_task_entries(run_id=run_id)
                context_delivery_ids = {
                    item.id
                    for item in entries
                    if item.source == "founder"
                    and item.kind in {"direction", "answer"}
                    and item.delivered_at is None
                }
                # Progress events never crowd out the conversation, and every entry this turn
                # will mark delivered is supplied however long ago it was queued.
                conversation = [item for item in entries if item.kind != "event"]
                recent_ids = {item.id for item in conversation[-50:]}
                transcript = [
                    {"source": item.source, "kind": item.kind, "content": item.content}
                    for item in conversation
                    if item.id in recent_ids or item.id in context_delivery_ids
                ]
                instruction = str((run.input or {}).get("instruction", "")).strip()
                activity_attempt = activity.info().attempt
                attempt_message = (
                    "Preparing an isolated project workspace."
                    if activity_attempt == 1
                    else "Retrying this turn in a fresh isolated project workspace."
                )
                await self._db.append_task_event(
                    run_id=run_id,
                    entry_id=uuid5(
                        NAMESPACE_URL,
                        f"tin-lite:{run_id}:turn:{turn_number}:attempt:{activity_attempt}:prepare",
                    ),
                    content=attempt_message,
                )

                async def record_task_event(event: SandboxTaskEvent) -> None:
                    try:
                        await self._db.append_task_event(
                            run_id=run_id,
                            entry_id=uuid5(
                                NAMESPACE_URL,
                                (
                                    f"tin-lite:{run_id}:turn:{turn_number}:"
                                    f"attempt:{activity_attempt}:event:{event.sequence}:{event.kind}"
                                ),
                            ),
                            content=event.message,
                        )
                    except Exception:
                        activity.logger.warning(
                            "project task progress projection failed",
                            extra={"run_id": str(run_id), "event_kind": event.kind},
                            exc_info=True,
                        )

                task_input = SandboxTaskInput(
                    execution_key=execution_key,
                    canonical_url=remotes.canonical_url,
                    canonical_auth_header=remotes.canonical_auth_header,
                    canonical_branch=project.canonical_branch,
                    ephemeral_url=remotes.ephemeral_url,
                    ephemeral_auth_header=remotes.ephemeral_auth_header,
                    ephemeral_branch=ephemeral_branch,
                    proxy_url=proxy_url,
                    no_proxy=public_host,
                    run_id=str(run_id),
                    context={"instruction": instruction, "transcript": transcript},
                    context_delivery_ids=tuple(str(value) for value in context_delivery_ids),
                    isolated=True,
                    timeout_seconds=self._settings.sandbox_timeout_seconds,
                    api_url=(
                        f"{self._settings.switchboard_public_url.rstrip('/')}/internal/codex-api/{run_id}/v1"
                    ),
                    rollout_sink=self._rollout_sink(
                        run_id=run_id,
                        generation=run.generation,
                        execution_key=execution_key,
                        stage="project_task",
                        sandbox_id=sandbox_id,
                    ),
                )

                async def call_task(supplied):
                    return await self._sandboxes.run_task_and_kill(
                        sandbox_id=sandbox_id, run_input=supplied, on_event=record_task_event
                    )

                task_result = recovered or await self._await_with_heartbeats(
                    codex_api.run_api_attempt(
                        db=self._db,
                        conn=conn,
                        run=run,
                        sandbox_id=sandbox_id,
                        run_input=task_input,
                        call=call_task,
                        turn_number=turn_number,
                    ),
                    details={"stage": "project_task", "turn": str(turn_number)},
                )
                task_diff = None
                if task_result.has_changes and task_result.outcome != "stopped":
                    task_diff, _ = await self._storage.get_task_branch_diff(
                        repo_id=project.state_repo_id,
                        branch=ephemeral_branch,
                        base_branch=project.canonical_branch,
                        expected_base_sha=expected_head_sha,
                    )
                # A recovered turn did not see messages arriving after its checkpoint.
                # Its receipt carries only the entries that were actually supplied.
                delivered_ids = {UUID(value) for value in task_result.delivered_entry_ids}
                for entry_id in delivered_ids:
                    await self._db.mark_task_entry_delivered(entry_id=entry_id, run_id=run_id)
                pending_directions = await self._db.undelivered_task_directions(run_id=run_id)
                projected_outcome = task_result.outcome
                if pending_directions and projected_outcome not in {"paused", "stopped"}:
                    projected_outcome = "continue"
                await self._db.project_task_outcome(
                    run_id=run_id,
                    outcome=projected_outcome,
                    summary=task_result.summary or "Codex finished the task turn.",
                    message=(
                        task_result.message
                        or task_result.summary
                        or "Codex finished the task turn."
                    ),
                    question=task_result.question,
                    task_diff=task_diff,
                    has_changes=task_result.has_changes,
                    execution_key=execution_key,
                )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={"outcome": projected_outcome},
                )
                await self._db.add_activity(
                    run_id=run_id,
                    event_type="sandbox_killed",
                    details={"stage": "project_task"},
                    dedupe_key=f"{execution_key}:sandbox_killed",
                )
                return projected_outcome
            except Exception as exc:
                if sandbox_id is not None:
                    with suppress(Exception):
                        await self._sandboxes.kill(sandbox_id)
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                raise

    @activity.defn(name="apply_project_task_changes")
    async def apply_project_task_changes(self, run_id_text: str) -> str:
        run_id = UUID(run_id_text)
        execution_key = f"{run_id}:task_apply"
        operation = "project_task_apply"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                return "applied"
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                run = await self._require_run(run_id)
                project = await self._require_project(run.project_id)
                self._require_active_lease(run)
                if (
                    run.lease_owner is None
                    or run.sandbox_id is None
                    or run.ephemeral_branch is None
                    or run.expected_head_sha is None
                    or run.task_diff is None
                ):
                    raise RuntimeError("task review has no complete fenced diff")
                if not await self._db.validate_lease(
                    project_id=run.project_id,
                    thread_id=run.thread_id,
                    generation=run.generation,
                    lease_owner=run.lease_owner,
                    fencing_token=run.fencing_token,
                    sandbox_id=run.sandbox_id,
                ):
                    raise StaleGenerationError("task generation no longer owns the session")
                async with self._db.project_state_lock(conn, project.id):
                    raw_diff = reviewed_task_diff(run.task_diff)
                    expected_diff_sha = str(run.task_diff["sha256"])
                    repo = await self._storage.get_repo(project.state_repo_id)
                    current_head_sha = await self._storage.head_sha(repo, project.canonical_branch)
                    if current_head_sha is None:
                        raise RuntimeError("project state repository has no canonical head")
                    canonical_sha = await self._storage.apply_task_diff(
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        expected_head_sha=current_head_sha,
                        raw_diff=raw_diff,
                        expected_diff_sha256=expected_diff_sha,
                        original_base_sha=run.expected_head_sha,
                        reviewed_files=run.task_diff["files"],
                        validate_lease=lambda: self._validate_procedure_publication_lease(run),
                        execution_key=execution_key,
                        run_id=str(run_id),
                    )
                await self._db.complete_task_approval(
                    run_id=run_id, canonical_commit_sha=canonical_sha
                )
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result={"canonical_commit_sha": canonical_sha},
                )
                return "applied"
            except Exception as exc:
                await self._db.fail_effect(
                    conn, execution_key=execution_key, error_message=_safe_failure(exc)
                )
                await self._db.defer_task_approval(
                    run_id=run_id,
                    summary=(
                        "Tin could not apply the reviewed changes to the latest project state. "
                        "The exact proposal remains isolated and can be reviewed again."
                    ),
                )
                return "retry"

    @activity.defn(name="record_project_task_stop")
    async def record_project_task_stop(self, run_id_text: str) -> None:
        await self._db.project_task_outcome(
            run_id=UUID(run_id_text),
            outcome="stopped",
            summary="Stopped by the founder.",
            message="The task was stopped. No changes were applied.",
        )

    @activity.defn(name="project_task_failure")
    async def project_task_failure(self, payload: dict[str, str]) -> None:
        run_id = UUID(payload["run_id"])
        run = await self._db.get_run(run_id)
        if run is not None and run.sandbox_id is not None:
            await self._sandboxes.kill(run.sandbox_id)
        await self._fail_run(run_id, payload, default="project task failed")
        await self._db.release_lease(run_id)

    async def _weekly_brief_effect(
        self,
        *,
        run_id: UUID,
        execute: Callable[[], Awaitable[dict[str, object]]],
    ) -> dict:
        execution_key = f"{run_id}:weekly_brief:model"
        operation = "weekly_brief_model"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                if existing.result is None:
                    raise RuntimeError("completed weekly brief effect has no result")
                return existing.result
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)
            try:
                await _refuse_repeated_model_request(
                    self._db, conn, run_id=run_id, step="weekly_brief", label="weekly brief"
                )
                with external_usage_scope(self._db, conn, run_id, "weekly_brief"):
                    result = await execute()
                await self._db.complete_effect(conn, execution_key=execution_key, result=result)
                return result
            except BaseException as exc:
                await _record_effect_failure(self._db, conn, execution_key=execution_key, exc=exc)
                if isinstance(exc, ObservationAlreadyRecorded):
                    raise _interrupted_model_request("weekly brief") from exc
                raise

    async def _pinned_native_reporter(self, run, reporter, key):
        # Test doubles and separately supplied implementations retain their own contracts.
        if not isinstance(
            reporter,
            (
                VisibilityAuditor,
                WeeklyBriefReporter,
                MemoryGardener,
                ScanReporter,
            ),
        ):
            return reporter
        from tin_lite.native_skill_pins import pinned_suite, suite_for_workflow

        if run.definition_commit_sha:
            definition = json.loads(
                await self._storage.read_canonical_artifact(
                    repo_id="registry/workflows",
                    commit_sha=run.definition_commit_sha,
                    path=f"workflows/{key}.json",
                )
            )
            suite = pinned_suite(definition, key)
        else:
            suite = suite_for_workflow(key, legacy=True)
        return type(reporter)(responses=reporter._responses, skill_suite=suite)

    async def _integration_evidence(self, project):
        from tin_lite.workflow_evidence import integration_inventory

        return json.dumps(await integration_inventory(self._db, project.id), sort_keys=True)

    async def _weekly_brief_sources(
        self,
        *,
        run_id: UUID,
        project,
        period_start: datetime,
        period_end: datetime,
    ) -> list[WeeklyBriefSource]:
        sources: list[WeeklyBriefSource] = []
        remaining = 220_000

        def append(label: str, artifact_ref: str, content: str) -> None:
            nonlocal remaining
            if remaining <= 0:
                return
            bounded = content.encode()[: min(16_000, remaining)].decode("utf-8", errors="ignore")
            if not bounded.strip():
                return
            sources.append(
                WeeklyBriefSource(label=label, artifact_ref=artifact_ref, content=bounded)
            )
            remaining -= len(bounded.encode())

        append(
            "current integration availability",
            f"tin.project://{project.id}/integrations",
            await self._integration_evidence(project),
        )

        list_files = getattr(self._storage, "list_canonical_files", None)
        if list_files is not None and getattr(project, "canonical_branch", None):
            paths, revision = await list_files(
                repo_id=project.state_repo_id, branch=project.canonical_branch
            )
            context_paths = [
                path for path in paths if path.startswith("context/") and path.endswith(".md")
            ][:3]
            for path in context_paths:
                content = await self._storage.read_canonical_artifact(
                    repo_id=project.state_repo_id, commit_sha=revision, path=path
                )
                append(
                    "founder and project context",
                    f"code.storage://{project.state_repo_id}@{revision}/{path}",
                    content[:8000].decode("utf-8", errors="ignore"),
                )

        if project.memory_commit_sha is not None and project.memory_index_path is not None:
            content = await self._storage.read_canonical_artifact(
                repo_id=project.state_repo_id,
                commit_sha=project.memory_commit_sha,
                path=project.memory_index_path,
            )
            append(
                "project memory",
                (
                    f"code.storage://{project.state_repo_id}"
                    f"@{project.memory_commit_sha}/{project.memory_index_path}"
                ),
                content.decode("utf-8"),
            )

        runs = await self._db.list_runs_for_period(
            project_id=project.id,
            period_start=period_start,
            period_end=period_end,
            exclude_run_id=run_id,
        )
        # Read decision evidence before general activity can exhaust the context budget.
        runs = sorted(
            runs, key=lambda r: 0 if (r.artifact_path or "").startswith("reports/analytics/") else 1
        )
        for source_run in runs:
            ref = source_run.artifact_ref or f"tin.run://{source_run.id}"
            body = None
            if source_run.canonical_commit_sha is not None and source_run.artifact_path is not None:
                content = await self._storage.read_canonical_artifact(
                    repo_id=project.state_repo_id,
                    commit_sha=source_run.canonical_commit_sha,
                    path=source_run.artifact_path,
                )
                try:
                    text = content.decode("utf-8")
                except UnicodeDecodeError:
                    pass  # Media stays represented by its run receipt and artifact reference.
                else:
                    if "\x00" not in text:
                        body = text
            if body is None:
                body = json.dumps(
                    {
                        "workflow": source_run.executor,
                        "status": source_run.status.value,
                        "summary": source_run.task_summary,
                        "result": source_run.task_result,
                        "error": source_run.error_message,
                    },
                    ensure_ascii=False,
                )
            append(source_run.executor, ref, body)

        events = await self._db.list_product_activity_for_period(
            project_id=project.id,
            period_start=period_start,
            period_end=period_end,
            exclude_run_id=run_id,
        )
        for event in events:
            append(
                event.workflow_title or event.event_type,
                f"tin.activity://{project.id}/{event.id}",
                json.dumps(
                    {
                        "occurred_at": event.created_at.isoformat(),
                        "event": event.event_type,
                        "summary": event.summary,
                        "details": event.details,
                    },
                    ensure_ascii=False,
                    sort_keys=True,
                ),
            )
        return sources

    async def _visibility_effect(
        self,
        *,
        run_id: UUID,
        step_id: str,
        operation: str,
        execute: Callable[[ResponseCheckpoint], Awaitable[dict[str, object]]],
    ) -> dict:
        execution_key = f"{run_id}:visibility:{step_id}"
        async with self._db.effect_lock(execution_key, operation) as (conn, existing):
            if existing is not None and existing.status == "completed":
                if existing.result is None:
                    raise RuntimeError("completed visibility effect has no result")
                return existing.result
            await self._db.start_effect(conn, execution_key=execution_key, operation=operation)

            async def checkpoint(request: ResponseRequest) -> dict:
                # This child receipt is serialized by the owning effect's lock and
                # reuses its connection. Accounting receipts remain metadata-only.
                response_key = f"{execution_key}:response"
                saved = await self._db.get_effect(response_key, conn=conn)
                if saved is not None:
                    if saved.status != "completed":
                        raise VisibilityRecoveryError(
                            "visibility model response could not be recovered; "
                            "the request was not repeated"
                        )
                    return read_visibility_response_checkpoint(saved.result)
                if (
                    await self._db.get_effect(
                        observation_key(run_id, f"visibility:{step_id}", "responses"), conn=conn
                    )
                    is not None
                ):
                    raise VisibilityRecoveryError(
                        "visibility model request was already attempted without a recoverable "
                        "response; the request was not repeated"
                    )
                # The provider's existing usage observation records dispatch intent.
                # A billing rejection before that intent must remain retryable as
                # an admission failure, not become an uncertain paid attempt here.
                response = await request()
                result = visibility_response_checkpoint(response)
                await self._db.start_effect(
                    conn, execution_key=response_key, operation="visibility_response_v1"
                )
                await self._db.complete_effect(conn, execution_key=response_key, result=result)
                return read_visibility_response_checkpoint(result)

            try:
                with external_usage_scope(self._db, conn, run_id, f"visibility:{step_id}"):
                    result = await execute(checkpoint)
                await self._db.complete_effect(
                    conn,
                    execution_key=execution_key,
                    result=result,
                )
                return result
            except Exception as exc:
                await self._db.fail_effect(
                    conn,
                    execution_key=execution_key,
                    error_message=_safe_failure(exc),
                )
                if isinstance(exc, (VisibilityProtocolError, VisibilityRecoveryError)):
                    raise ApplicationError(
                        str(exc), type=type(exc).__name__, non_retryable=True
                    ) from exc
                raise

    async def _visibility_sources(self, *, run_id: UUID, project) -> list[VisibilitySource]:
        if project.memory_commit_sha is not None and project.memory_index_path is not None:
            content = await self._storage.read_canonical_artifact(
                repo_id=project.state_repo_id,
                commit_sha=project.memory_commit_sha,
                path=project.memory_index_path,
            )
            return [
                VisibilitySource(
                    label="current integration availability",
                    artifact_ref=f"tin.project://{project.id}/integrations",
                    content=await self._integration_evidence(project),
                ),
                VisibilitySource(
                    label="project memory",
                    artifact_ref=(
                        f"code.storage://{project.state_repo_id}"
                        f"@{project.memory_commit_sha}/{project.memory_index_path}"
                    ),
                    content=content.decode("utf-8"),
                ),
            ]
        sources: list[VisibilitySource] = [
            VisibilitySource(
                label="current integration availability",
                artifact_ref=f"tin.project://{project.id}/integrations",
                content=await self._integration_evidence(project),
            )
        ]
        for source_run in await self._db.list_memory_source_runs(
            project_id=project.id,
            exclude_run_id=run_id,
        ):
            if source_run.executor == VISIBILITY_AUDIT_WORKFLOW_NAME:
                continue
            if (
                source_run.canonical_commit_sha is None
                or source_run.artifact_path is None
                or source_run.artifact_ref is None
            ):
                raise RuntimeError("visibility source run has no durable artifact")
            content = await self._storage.read_canonical_artifact(
                repo_id=project.state_repo_id,
                commit_sha=source_run.canonical_commit_sha,
                path=source_run.artifact_path,
            )
            sources.append(
                VisibilitySource(
                    label=source_run.executor,
                    artifact_ref=source_run.artifact_ref,
                    content=content.decode("utf-8"),
                )
            )
        return sources

    async def _require_run(self, run_id: UUID):
        run = await self._db.get_run(run_id)
        if run is None:
            raise LookupError(f"run {run_id} does not exist")
        return run

    def _require_integrations(self) -> IntegrationService:
        if self._integrations is None:
            raise RuntimeError("integration service is not configured")
        return self._integrations

    async def _connected_workspace(
        self, *, project_id: UUID, capabilities: tuple[str, ...]
    ) -> IntegrationConnection:
        connection = await self._db.get_integration_connection(
            project_id=project_id,
            provider_key=GOOGLE_WORKSPACE_PROVIDER,
        )
        if (
            connection is None
            or connection.status != "connected"
            or not connection.external_account_id
        ):
            raise RuntimeError("Google Workspace is not connected")
        granted_capabilities = connection.configuration.get("granted_capabilities", [])
        if not isinstance(granted_capabilities, list) or not set(capabilities).issubset(
            granted_capabilities
        ):
            raise RuntimeError("Google Workspace does not grant the procedure's capabilities")
        return connection

    async def _resolve_test_identity(
        self, *, run: WorkflowRun, procedure: PinnedCodexProcedure
    ) -> tuple[ProjectTestIdentity, str]:
        """Bind the run's product account once and say whether it was created or reused.

        A retried attempt returns the same identity. A procedure that declares
        `identity.reuse: active` first binds the project's newest active account on the run's
        product host, minted by an earlier run, and only mints a new one when none exists and
        `identity.create` allows it.
        """
        existing = await self._db.get_test_identity_for_run(run_id=run.id)
        if existing is not None:
            mode = await self._db.get_test_identity_use_mode(run_id=run.id)
            return existing, mode or "created"
        product_url = (run.input or {}).get("product_url")
        try:
            host = artifact_host(product_url)
        except ValueError as exc:
            raise RuntimeError("test identities require a product URL with a hostname") from exc
        if procedure.identity.reuse == IDENTITY_REUSE_ACTIVE:
            reusable = await self._db.find_reusable_test_identity(
                project_id=run.project_id, target_host=host
            )
            if reusable is not None:
                bound = await self._db.bind_test_identity_to_run(
                    run_id=run.id, identity_id=reusable.id, project_id=run.project_id
                )
                await self._db.add_activity(
                    run_id=run.id,
                    event_type="test_identity_reused",
                    details={
                        "identity_id": str(bound.id),
                        "created_by_run_id": str(bound.created_by_run_id),
                        "target_host": host,
                    },
                    dedupe_key=f"{run.id}:test_identity_reused",
                )
                return bound, "reused"
        if not procedure.identity.create:
            raise RuntimeError("no active test identity exists for this product host")
        return await self._ensure_test_identity(run=run, procedure=procedure, host=host), "created"

    async def _ensure_test_identity(
        self, *, run: WorkflowRun, procedure: PinnedCodexProcedure, host: str | None = None
    ) -> ProjectTestIdentity:
        """Mint the run's product account once; retries reuse the same alias and password."""
        existing = await self._db.get_test_identity_for_run(run_id=run.id)
        if existing is not None:
            return existing
        connection = await self._connected_workspace(
            project_id=run.project_id, capabilities=("gmail.messages.read",)
        )
        mailbox = connection.configuration.get("email")
        if not isinstance(mailbox, str) or mailbox.count("@") != 1:
            raise RuntimeError("Google Workspace connection has no mailbox address")
        if host is None:
            product_url = (run.input or {}).get("product_url")
            host = urlsplit(str(product_url)).hostname if isinstance(product_url, str) else None
        if not host:
            raise RuntimeError("test identities require a product URL with a hostname")
        identity_id = uuid4()
        local, _, domain = mailbox.partition("@")
        alias = f"{local}+tin-{identity_id.hex[:8]}@{domain}"
        password = secrets.token_urlsafe(18)
        ciphertext, key_version = self._require_integrations().seal_test_identity_password(
            project_id=run.project_id, identity_id=identity_id, password=password
        )
        return await self._db.create_test_identity(
            identity_id=identity_id,
            project_id=run.project_id,
            run_id=run.id,
            target_host=host.casefold(),
            label=f"{procedure.workflow_key} {run.id.hex[:8]}",
            email=alias,
            auth_kind="password",
            password_ciphertext=ciphertext,
            credential_key_version=key_version,
            phone_number=getattr(self._settings, "test_phone_number", None),
        )

    async def _settled_procedure_checkpoint(self, *, run, project, procedure, content, revision):
        """The validated output Tin keeps, and the revision that holds it.

        A section-owning procedure contributes only its own section; the rest of the index comes
        from the pinned base. The sandbox's checkpoint holds Codex's whole file, so a changed
        index is staged as its own ephemeral commit and the checkpoint, its hash, recovery and
        publication all refer to the same bytes. Re-assembly is deterministic, so a recovery
        stages nothing new.
        """
        base = await self._procedure_artifact_base(run=run, procedure=procedure)
        settled = settle_procedure_artifact(content, spec=procedure, base=base)
        validate_procedure_artifact(settled, spec=procedure, base=base)
        if settled == content:
            return content, revision
        staged = await self._storage.stage_native_output(
            repo_id=project.state_repo_id,
            branch=project.canonical_branch,
            run_id=str(run.id),
            generation=run.generation,
            path=procedure.output_path,
            content=settled,
            executor=CODEX_PROCEDURE_EXECUTOR,
        )
        return settled, staged

    async def _procedure_artifact_base(
        self, *, run: WorkflowRun, procedure: PinnedCodexProcedure
    ) -> bytes | None:
        """The canonical content a section-owning procedure must keep outside its section."""
        if procedure.output_section is None or procedure.output_path is None:
            return None
        if run.expected_head_sha is None:
            raise RuntimeError("procedure run has no pinned canonical head")
        project = await self._require_project(run.project_id)
        return await self._storage.read_canonical_artifact_if_exists(
            repo_id=project.state_repo_id,
            commit_sha=run.expected_head_sha,
            path=procedure.output_path,
        )

    async def _load_run_card(self, run_id, procedure):
        if procedure.workflow_key != QA_SIGNUP_WALKTHROUGH_WORKFLOW_NAME:
            return None
        from tin_lite.run_payment_card import load

        return await load(self._db, self._require_integrations(), run_id=run_id)

    async def _reject_card_leak(self, *, run_id, procedure, content):
        from tin_lite.payment_card_guard import reject_card_leak

        reject_card_leak(content, await self._load_run_card(run_id, procedure))

    async def _reject_identity_leak(self, *, run_id: UUID, content: bytes) -> None:
        identity = await self._db.get_test_identity_for_run(run_id=run_id)
        if identity is None:
            return
        password = self._require_integrations().open_test_identity_password(identity)
        if password and password.encode("utf-8") in content:
            raise RuntimeError("procedure artifact contains the test identity secret")

    async def _check_private_attempt(self, run, workflow):
        if workflow.project_id is None:
            return
        from tin_lite.private_workflows import require_private_execution

        require_private_execution(self._settings, workflow, run.project_id)
        if not run.started_by_clerk_user_id or not await self._db.has_project_access(
            project_id=run.project_id, clerk_user_id=run.started_by_clerk_user_id
        ):
            raise LookupError(
                "The private workflow's initiating member no longer has project access"
            )

    async def _pin_procedure_connections(self, run_id: UUID, workflow, procedure) -> None:
        """Pin each optional service binding's state (connected or not) before the agent
        starts, so its calls get one answer for the whole run (code_services)."""
        from tin_lite.code_services import CodeServices, optional_services

        if not optional_services(workflow, procedure):
            return
        run = await self._require_run(run_id)
        async with self._db.pool.acquire() as conn:
            await CodeServices(
                database=self._db,
                integrations=self._integrations,
                authorize=None,
                settings=self._settings,
            ).connections(conn=conn, run=run, workflow=workflow, spec=procedure)

    async def _pinned_codex_procedure(self, run_id: UUID) -> tuple[Workflow, PinnedCodexProcedure]:
        run = await self._require_run(run_id)
        if run.executor != CODEX_PROCEDURE_EXECUTOR:
            raise RuntimeError("run is not a Codex procedure")
        if run.definition_commit_sha is None:
            raise RuntimeError("Codex procedure run did not pin a definition commit")
        workflow_definition = await self._db.get_workflow(run.workflow_id)
        if workflow_definition is None:
            raise RuntimeError("Codex procedure workflow definition is unavailable")
        if workflow_definition.project_id is not None:
            from tin_lite.private_workflows import validate_private_definition
            from tin_lite.workflow_packages import load_workflow_source

            project = await self._require_project(run.project_id)
            if (
                workflow_definition.project_id != run.project_id
                or workflow_definition.definition_repo_id != project.state_repo_id
            ):
                raise RuntimeError("private procedure source does not belong to its project")
            source = await load_workflow_source(
                storage=self._storage,
                repo_id=project.state_repo_id,
                commit_sha=run.definition_commit_sha,
                definition_path=workflow_definition.definition_path,
            )
            validate_private_definition(source.definition)
            workflow_definition = replace(
                workflow_definition,
                definition=source.definition,
                current_commit_sha=run.definition_commit_sha,
            )
        procedure = await load_pinned_codex_procedure(
            storage=self._storage,
            repo_id=workflow_definition.definition_repo_id,
            commit_sha=run.definition_commit_sha,
            definition_path=workflow_definition.definition_path,
        )
        procedure = procedure.resolve_inputs(
            run.input or {}, started_at=run.created_at, run_id=run.id
        )
        from tin_lite import content_draft

        if procedure.output_validator in content_draft.VALIDATORS:
            from tin_lite.content_draft_sources import ContentDraftSources

            prepared = await ContentDraftSources(database=self._db, storage=self._storage).saved(
                run.id
            )
            procedure = replace(procedure, content_draft_context=prepared)
        if procedure.output_validator == "brand-design-capture.v1":
            from tin_lite.brand_capture import BrandCaptureSources

            prepared = await BrandCaptureSources(database=self._db, storage=self._storage).saved(
                run.id
            )
            procedure = replace(procedure, brand_capture_context=prepared)
        if procedure.output_validator == "content-refresh.v1":
            from tin_lite.content_refresh_sources import ContentRefreshSources

            prepared = await ContentRefreshSources(database=self._db, storage=self._storage).saved(
                run.id
            )
            procedure = replace(procedure, refresh_context=prepared)
        if procedure.output_validator in BRANDED_DIAGRAM_VALIDATORS and run.expected_head_sha:
            from tin_lite.brand_diagrams import prepare

            context = await prepare(
                self._storage,
                await self._require_project(run.project_id),
                run.expected_head_sha,
                validator=procedure.output_validator,
            )
            procedure = replace(procedure, diagram_brand_context=context)
        if run.review_source_run_id is not None:
            from tin_lite.workflow_reviews import saved_revision_context

            revision = await saved_revision_context(self._db, self._storage, run)
            if revision is None:
                raise RuntimeError("The revision's pinned feedback context is missing.")
            procedure = replace(procedure, review_revision_context=revision)
        if procedure.workflow_key != workflow_definition.key:
            raise RuntimeError("pinned Codex procedure key does not match its catalog row")
        return workflow_definition, procedure

    async def _pinned_site_health_model_route(self, run_id: UUID) -> str:
        run = await self._require_run(run_id)
        if run.executor != SITE_HEALTH_WORKFLOW_NAME or run.definition_commit_sha is None:
            raise RuntimeError("site-health run did not pin its definition")
        workflow_definition = await self._db.get_workflow(run.workflow_id)
        if workflow_definition is None:
            raise RuntimeError("site-health workflow definition is unavailable")
        if workflow_definition.current_commit_sha == run.definition_commit_sha:
            definition = workflow_definition.definition
        else:
            raw = await self._storage.read_canonical_artifact(
                repo_id=workflow_definition.definition_repo_id,
                commit_sha=run.definition_commit_sha,
                path=workflow_definition.definition_path,
            )
            try:
                definition = json.loads(raw)
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise RuntimeError("pinned site-health definition is invalid") from exc
        if (
            not isinstance(definition, dict)
            or definition.get("key") != SITE_HEALTH_WORKFLOW_NAME
            or definition.get("executor") != SITE_HEALTH_WORKFLOW_NAME
        ):
            raise RuntimeError("pinned site-health definition does not match its executor")
        return validate_site_health_model_route(definition)

    async def _require_project(self, project_id: UUID):
        project = await self._db.get_project(project_id)
        if project is None:
            raise LookupError(f"project {project_id} does not exist")
        return project

    @staticmethod
    def _require_active_lease(run) -> None:
        if not run.lease_active:
            raise StaleGenerationError("run generation does not own the active lease")


def _cancelled_by_tin(exc: BaseException) -> bool:
    """Temporal cancelled this attempt for its own reasons (a heartbeat timeout, a worker
    stopping), not because someone stopped the run."""
    if not isinstance(exc, asyncio.CancelledError):
        return False
    details = activity.cancellation_details()
    return details is not None and not details.cancel_requested


def _safe_failure(exc: BaseException) -> str:
    """Name the exception with its text, so a failed receipt says what actually went wrong.
    Receipts are operator records; founder text comes from failures.receipt_failure."""
    text = scrub_secrets(" ".join(str(exc).split()))
    return f"{type(exc).__name__}: {text or 'operation failed'}"[:FAILURE_MESSAGE_LIMIT]


INTERRUPTED_MODEL_REQUEST = (
    "the model request was interrupted and was not repeated; start the run again"
)


def _interrupted_model_request(label: str) -> ApplicationError:
    """A metered request whose outcome is unknown is never bought again on retry."""
    return ApplicationError(
        f"{label}: {INTERRUPTED_MODEL_REQUEST}",
        type="ModelRequestInterrupted",
        non_retryable=True,
    )


async def _refuse_repeated_model_request(db, conn, *, run_id: UUID, step: str, label: str) -> None:
    if await db.get_effect(observation_key(run_id, step, "responses"), conn=conn) is not None:
        raise _interrupted_model_request(label)


async def _record_effect_failure(db, conn, *, execution_key: str, exc: BaseException) -> None:
    """Mark the owning receipt failed even while the activity is being cancelled.

    A deploy cancels in-flight activities; a receipt left 'started' would hide the
    interruption from the next attempt. The write finishes before the effect lock
    (and its connection) is released, then the cancellation continues.
    """
    write = asyncio.ensure_future(
        db.fail_effect(conn, execution_key=execution_key, error_message=_safe_failure(exc))
    )
    interrupted = False
    while True:
        try:
            await asyncio.shield(write)
            break
        except asyncio.CancelledError:
            if write.done():
                raise
            interrupted = True
    if interrupted and not isinstance(exc, asyncio.CancelledError):
        raise asyncio.CancelledError
