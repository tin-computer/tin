"""Deterministic activity routing; the original queue also drains legacy history.

Only the explicit trusted allowlist can leave the bounded Codex queue. There
is no semaphore inside polled activities and no second workflow engine.
"""

from __future__ import annotations

from temporalio import workflow
from temporalio.worker import (
    Interceptor,
    StartActivityInput,
    WorkflowInboundInterceptor,
    WorkflowInterceptorClassInput,
    WorkflowOutboundInterceptor,
)
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner, SandboxRestrictions

CODEX_ACTIVITIES = frozenset(
    {
        "create_design_sandbox",
        "persist_design_artifact",
        "execute_code_workflow",
        "create_codex_procedure_sandbox",
        "persist_codex_procedure_artifact",
        "run_project_task_turn",
    }
)
COLLECTION_ACTIVITIES = frozenset(
    {
        "collection_prepare",
        "collection_poll",
        "collection_publish",
        "collection_failure",
        # Engagement reads use the same LinkedIn sandbox, so they share its bounded lane.
        "linkedin_engagers_posts",
        "linkedin_engagers_reactions",
        "linkedin_viewers_read",
        "linkedin_viewers_ids",
        "linkedin_connections_read",
        "linkedin_connections_positions",
        "linkedin_feed_read",
        "linkedin_feed_details",
        "linkedin_inbox_conversations",
        "linkedin_inbox_messages",
        # A connection request and the reads of who accepted use the same sandbox.
        "linkedin_engagers_accepted",
        "linkedin_viewers_accepted",
        "linkedin_requests_send",
        "linkedin_requests_check",
        "linkedin_campaign_accepted",
        "linkedin_campaign_conversations",
        "linkedin_campaign_messages",
        "linkedin_messages_send",
        "campaigns_accepted",
        "campaigns_conversations",
        "campaigns_messages",
        "campaigns_send",
    }
)

TRUSTED_ACTIVITIES = frozenset(
    {
        "x_draft_prepare",
        "x_draft_step",
        "x_draft_finish",
        "x_draft_failure",
        "x_feedback_generate",
        "x_feedback_publish",
        "x_feedback_failure",
        "x_style_prepare",
        "x_style_extract",
        "x_style_propose",
        "x_style_record_approval",
        "x_style_publish",
        "x_style_failure",
        "x_publish_execute",
        "x_publish_failure",
        "linkedin_publish_execute",
        "linkedin_publish_failure",
        "linkedin_listen_start",
        "linkedin_listen_prepare",
        "linkedin_listen_read",
        "linkedin_listen_finish",
        "linkedin_listen_failure",
        "linkedin_results_prepare",
        "linkedin_results_read",
        "linkedin_results_publish",
        "linkedin_results_failure",
        "linkedin_engagers_prepare",
        "linkedin_engagers_score",
        "linkedin_engagers_publish",
        "linkedin_engagers_failure",
        "linkedin_viewers_prepare",
        "linkedin_viewers_score",
        "linkedin_viewers_publish",
        "linkedin_viewers_failure",
        "linkedin_connections_prepare",
        "linkedin_connections_publish",
        "linkedin_connections_failure",
        "linkedin_feed_prepare",
        "linkedin_feed_publish",
        "linkedin_feed_failure",
        "linkedin_inbox_prepare",
        "linkedin_inbox_publish",
        "linkedin_inbox_failure",
        "linkedin_requests_prepare",
        "linkedin_requests_next",
        "linkedin_requests_finish",
        "linkedin_requests_failure",
        "linkedin_campaign_prepare",
        "linkedin_campaign_top_up",
        "linkedin_campaign_publish",
        "linkedin_campaign_failure",
        "campaigns_prepare",
        "campaigns_enroll",
        "campaigns_top_up",
        "campaigns_replies",
        "campaigns_draft",
        "campaigns_next",
        "campaigns_publish",
        "campaigns_failure",
        "linkedin_messages_prepare",
        "linkedin_messages_next",
        "linkedin_messages_finish",
        "linkedin_messages_failure",
        "people_rate_score",
        "people_rate_phones",
        "people_rate_publish",
        "people_rate_failure",
        "meeting_tasks_propose",
        "meeting_tasks_file",
        "meeting_tasks_failure",
        "crm_sync_run",
        "crm_sync_publish",
        "crm_sync_failure",
        # Daily intelligence's world feed: long paced reads and the judge's bookkeeping.
        "intel_world_prepare",
        "intel_world_fetch",
        "intel_world_load",
        "intel_world_judge_start",
        "intel_world_judge_retry",
        "intel_world_judge_collect",
        "intel_world_unwrap",
        "intel_world_publish",
        "intel_world_post",
        "intel_world_finish",
        "intel_world_failure",
        # A client's daily brief: the same paced reads and bookkeeping.
        "intel_daily_prepare",
        "intel_daily_fetch",
        "intel_daily_load",
        "intel_daily_judge_start",
        "intel_daily_judge_retry",
        "intel_daily_judge_collect",
        "intel_daily_publish",
        "intel_daily_post",
        "intel_daily_finish",
        "intel_daily_failure",
        "weekly_update_prepare",
        "weekly_update_gather",
        "weekly_update_writer_start",
        "weekly_update_writer_retry",
        "weekly_update_collect",
        "weekly_update_publish",
        "weekly_update_request_review",
        "weekly_update_expire",
        "weekly_update_record_approval",
        "weekly_update_post",
        "weekly_update_finish",
        "weekly_update_failure",
        # A client's X List seeding: one paced write per step.
        "intel_x_seed_create",
        "intel_x_seed_add",
        "rb2b_record",
        "rb2b_enrich",
        "rb2b_rate",
        "rb2b_notify",
        "rb2b_warm",
        "rb2b_publish",
        "rb2b_failure",
        "people_engagement_refresh",
        "rb2b_company_judge",
        "rb2b_company_find",
        "rb2b_company_rate",
        "rb2b_company_notify",
        "ai_answers_measure",
        # A homepage lead's Growth Channel Report: site reads, Delegate jobs, two model calls.
        "growth_report_triage",
        "growth_report_collect",
        "growth_report_score",
        "growth_report_build",
        "growth_report_send",
        "growth_report_finish",
        "growth_report_failure",
        # The AI Visibility panel: pin, ask the model engines, judge, store the week.
        "ai_visibility_prepare",
        "ai_visibility_ask",
        "ai_visibility_judge",
        "ai_visibility_publish",
        "ai_visibility_failure",
        "apply_project_task_changes",
        "awesome_submit_apply",
        "awesome_submit_draft",
        "awesome_submit_failure",
        "awesome_submit_prepare",
        "awesome_submit_publish",
        "awesome_submit_record_approval",
        "awesome_submit_request_review",
        "payment_recovery_apply",
        "payment_recovery_draft",
        "payment_recovery_expire",
        "payment_recovery_failure",
        "payment_recovery_gather",
        "payment_recovery_prepare",
        "payment_recovery_publish",
        "payment_recovery_record_approval",
        "payment_recovery_request_review",
        "character_approval",
        "character_design",
        "character_failure",
        "character_project",
        "character_review",
        "check_email_campaign_reply",
        "publish_code_workflow",
        "review_code_workflow",
        "approve_code_workflow",
        "project_code_workflow",
        "fail_code_workflow",
        "commit_codex_procedure_artifact",
        "announce_codex_procedure_result",
        "merge_codex_procedure_pull_request",
        "share_codex_procedure_result",
        "commit_design_canonically",
        "complete_email_campaign",
        "complete_email_campaign_recipient",
        "content_plan_execute",
        "content_plan_approved",
        "content_plan_research",
        "content_plan_failure",
        "deliver_content_draft",
        "dispatch_scheduled_workflow",
        "draft_site_health_improvement",
        "email_campaign_follow_up_delay",
        "fail_email_campaign_recipient",
        "garden_project_memory",
        "generate_scan_report",
        "generate_visibility_audit",
        "generate_weekly_brief",
        "growth_onboarding_approval",
        "growth_onboarding_failure",
        "growth_onboarding_prepare",
        "growth_onboarding_report",
        "growth_onboarding_review",
        "growth_onboarding_setup",
        "growth_onboarding_step",
        "growth_plan_failure",
        "growth_plan_prepare",
        "growth_plan_publish",
        "growth_plan_write",
        "keyword_collect",
        "keyword_failure",
        "keyword_inspect",
        "keyword_inspect_batch",
        "keyword_prepare",
        "keyword_project",
        "keyword_publish",
        "keyword_review",
        "keyword_sample_count",
        "list_email_campaign_recipients",
        "open_site_health_pull_request",
        "organic_brand_checks",
        "organic_end_crawl",
        "organic_failure",
        "organic_observe",
        "organic_poll_crawl",
        "organic_prepare",
        "organic_prepare_panel",
        "organic_prepare_ai_engines",
        "organic_project",
        "organic_publish",
        "organic_start_crawl",
        "organic_system_failure",
        "organic_system_finish",
        "organic_system_measurement",
        "organic_system_prepare",
        "organic_system_progress",
        "organic_system_refresh",
        "organic_system_step",
        "organic_system_step_failure",
        "organic_system_weekly_articles",
        "organic_system_weekly_articles_failure",
        "paid_ads_assess",
        "paid_ads_failure",
        "paid_ads_gather",
        "paid_ads_prepare",
        "paid_ads_project",
        "paid_ads_publish",
        "paid_ads_research",
        "paid_ads_launch_apply",
        "paid_ads_launch_draft",
        "paid_ads_launch_failure",
        "paid_ads_launch_gather",
        "paid_ads_launch_prepare",
        "paid_ads_launch_publish",
        "paid_ads_launch_record_approval",
        "paid_ads_launch_request_review",
        "paid_ads_launch_settle_setup",
        "paid_ads_monitor_apply",
        "paid_ads_monitor_decide",
        "paid_ads_monitor_failure",
        "paid_ads_monitor_prepare",
        "paid_ads_monitor_propose",
        "paid_ads_monitor_publish",
        "paid_ads_monitor_read",
        "prepare_codex_procedure",
        "prepare_email_campaign",
        "prerequisite_wait",
        "project_codex_procedure_failure",
        "project_codex_procedure_result",
        "project_design_failure",
        "project_design_result",
        "project_email_campaign_failure",
        "project_memory_failure",
        "project_memory_result",
        "project_scan_failure",
        "project_scan_result",
        "project_site_health_failure",
        "project_site_health_result",
        "project_task_failure",
        "project_visibility_failure",
        "project_visibility_result",
        "project_weekly_brief_failure",
        "project_weekly_brief_result",
        "record_codex_procedure_approval",
        "record_email_campaign_approval",
        "record_project_task_stop",
        "request_codex_procedure_review",
        "receive_workflow_revision",
        "request_email_campaign_review",
        "reserve_email_campaign_delivery",
        "resolve_codex_project",
        "send_email_campaign_recipient",
        "style_extract",
        "style_failure",
        "style_prepare",
        "style_propose",
        "style_publish",
        "style_record_approval",
    }
)


def trusted_task_queue(base: str) -> str:
    return f"{base}-trusted"


def collection_task_queue(base: str) -> str:
    return f"{base}-connections"


class ActivityLaneInterceptor(Interceptor):
    def workflow_interceptor_class(
        self,
        input: WorkflowInterceptorClassInput,
    ) -> type[WorkflowInboundInterceptor]:
        return _LaneInbound


class _LaneInbound(WorkflowInboundInterceptor):
    def init(self, outbound: WorkflowOutboundInterceptor) -> None:
        super().init(_LaneOutbound(outbound))


class _LaneOutbound(WorkflowOutboundInterceptor):
    def start_activity(self, input: StartActivityInput) -> workflow.ActivityHandle:
        base = workflow.info().task_queue
        if input.activity in TRUSTED_ACTIVITIES and input.task_queue in (None, base):
            input.task_queue = trusted_task_queue(base)
            # The workflow worker must not eagerly execute a trusted activity
            # on its legacy/Codex slot.
            input.disable_eager_execution = True
        if input.activity in COLLECTION_ACTIVITIES and input.task_queue in (None, base):
            input.task_queue = collection_task_queue(base)
            input.disable_eager_execution = True
        return super().start_activity(input)


def workflow_runner() -> SandboxedWorkflowRunner:
    """The workflow sandbox, with the process log handler's library passed through.

    The MCP server installs a Rich handler on the root logger, and log handlers run on the
    workflow thread. Re-importing Rich inside the sandbox fails, which turned one
    `workflow.logger` call into a workflow task that failed on every retry. Rich only
    renders log records; it takes no part in workflow commands or replay.
    """
    return SandboxedWorkflowRunner(
        restrictions=SandboxRestrictions.default.with_passthrough_modules("rich")
    )
