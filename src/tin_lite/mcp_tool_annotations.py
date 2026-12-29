"""Behavior hints for every tool on Tin's main MCP server.

Clients use these to decide what needs the person's confirmation, and directories check
them: a read changes nothing; a write says whether it can change or remove data that is
already there (destructive) or only adds (not destructive); open world means it reaches
outside Tin (X, LinkedIn, Google, GitHub, Stripe, Slack, email, or a run that may). A new
tool needs a line here: `apply_tool_annotations` refuses to start a server with a tool it
can't find. The public plugin keeps its own table, `SHARED_TOOLS` in mcp_public.py, and a
test holds the two to the same answers.
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations


def _read(*, world: bool = False) -> ToolAnnotations:
    return ToolAnnotations(
        readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=world
    )


def _write(*, destructive: bool, idempotent: bool = False, world: bool = False) -> ToolAnnotations:
    return ToolAnnotations(
        readOnlyHint=False,
        destructiveHint=destructive,
        idempotentHint=idempotent,
        openWorldHint=world,
    )


READ = _read()
READ_WORLD = _read(world=True)
# Only adds: a new record, file, link, draft, preview or run. Never changes what exists.
ADD = _write(destructive=False)
ADD_SAME = _write(destructive=False, idempotent=True)
ADD_WORLD = _write(destructive=False, world=True)
ADD_WORLD_SAME = _write(destructive=False, idempotent=True, world=True)
# Changes, replaces, stops or removes something that exists.
CHANGE = _write(destructive=True)
CHANGE_SAME = _write(destructive=True, idempotent=True)
CHANGE_WORLD = _write(destructive=True, world=True)
CHANGE_WORLD_SAME = _write(destructive=True, idempotent=True, world=True)

TOOL_ANNOTATIONS: dict[str, ToolAnnotations] = {
    # Billing
    "get_project_spending": READ,
    "estimate_workflow_run": READ,
    "quote_workflow_run": ADD,
    "get_run_charge": READ,
    "set_project_spending_limits": CHANGE_SAME,
    "create_billing_checkout": ADD_WORLD,
    "list_billing_payments": READ,
    "enroll_billing_test": CHANGE_WORLD_SAME,
    # Work board
    "list_work": READ,
    "add_work": ADD,
    "update_work": CHANGE,
    "list_work_streams": READ,
    "set_work_status": CHANGE_SAME,
    "set_stream_owner": CHANGE_SAME,
    "log_work": CHANGE,
    "read_log": READ,
    "list_ops_issues": READ,
    "snooze_ops_issue": CHANGE_SAME,
    # Brand and authors
    "get_brand_guide": READ,
    "get_brand": READ,
    "list_project_authors": READ,
    "select_project_member_author": CHANGE_SAME,
    "save_project_author": CHANGE_SAME,
    # People
    "list_people": READ,
    "add_people": ADD_SAME,
    "tag_people": CHANGE_SAME,
    "list_leads": READ,
    "get_lead": READ,
    "update_leads": CHANGE_SAME,
    "add_to_campaign": CHANGE_SAME,
    "remove_from_campaign": CHANGE_SAME,
    "import_leads": CHANGE_SAME,
    "list_replies": READ,
    "list_campaigns": READ,
    "get_campaign": READ,
    "create_campaign": ADD,
    "update_campaign": CHANGE_SAME,
    "update_sequence": CHANGE_SAME,
    "connection_request_results": READ,
    "get_person": READ,
    "update_person": CHANGE_SAME,
    "add_person_note": ADD,
    "delete_person_note": CHANGE_SAME,
    "forget_person": CHANGE_SAME,
    "send_connection_requests": ADD_WORLD,
    "cancel_connection_request": CHANGE_SAME,
    # Content
    "get_writing_style_guide": READ,
    "get_content_draft_sources": READ,
    "get_content_delivery_settings": READ,
    "save_content_delivery_settings": CHANGE_SAME,
    "retry_content_delivery": CHANGE_WORLD,
    "list_open_decisions": READ,
    "get_film": ADD,
    "prepare_file_upload": ADD,
    "decide_film": CHANGE_SAME,
    # Website
    "list_website_changes": READ,
    "approve_website_change": CHANGE_SAME,
    "decline_website_change": CHANGE_SAME,
    "preflight_website_change": ADD_WORLD,
    "get_protected_paths": READ,
    "set_protected_paths": CHANGE_SAME,
    "request_indexing": ADD_WORLD,
    "get_indexing_requests": READ,
    "read_console": ADD_WORLD_SAME,
    "console_action": ADD_WORLD_SAME,
    "get_console_job": READ,
    "get_site_analytics": READ,
    "get_analytics_install": READ,
    # Business facts and intelligence
    "read_intel_stories": READ,
    "get_official_profiles": READ,
    "set_official_profiles": CHANGE_SAME,
    # Projects and workspaces
    "list_projects": READ,
    "list_workspaces": READ,
    "create_personal_project": ADD_SAME,
    "create_project": ADD,
    "delete_project": CHANGE_SAME,
    "get_started": READ,
    "record_onboarding_picks": CHANGE_SAME,
    # Private workflow packages
    "get_workflow_authoring_guide": READ,
    "validate_workflow_package": READ,
    "inspect_workflow_candidate": READ,
    "qualify_workflow_package": READ,
    "evaluate_workflow_case": ADD_WORLD,
    "activate_workflow_package": CHANGE_SAME,
    "archive_private_workflow": CHANGE_SAME,
    # Workflows and saved configurations
    "list_workflows": READ,
    "get_workflow": READ,
    "list_project_workflows": READ,
    "get_code_workflow_setup": READ,
    "create_project_workflow": ADD,
    "update_project_workflow": CHANGE_SAME,
    "set_project_workflow_paused": CHANGE_SAME,
    "archive_project_workflow": CHANGE_SAME,
    "list_slack_channels": READ_WORLD,
    "set_summary_destinations": CHANGE_SAME,
    # Runs
    "start_workflow": ADD_WORLD,
    "start_project_workflow": ADD_WORLD,
    # Reading status can refresh the stored public-page probe.
    "get_run": ADD_WORLD_SAME,
    "get_run_usage": READ,
    "list_activity": READ,
    "list_project_runs": READ,
    "read_run_output": READ,
    "compare_run_output": READ,
    "get_run_output_resolution": READ,
    "resolve_run_output": CHANGE,
    "send_project_task_message": ADD,
    "stop_procedure": CHANGE_SAME,
    "stop_organic_audit": CHANGE_SAME,
    "stop_organic_system": CHANGE_SAME,
    "stop_keyword_plan": CHANGE_SAME,
    "stop_paid_ads_assessment": CHANGE_SAME,
    "stop_paid_ads_launch": CHANGE_SAME,
    "stop_paid_ads_monitor": CHANGE_SAME,
    "stop_email_campaign": CHANGE_SAME,
    "stop_content_plan": CHANGE_SAME,
    # Content plans
    "read_content_plan": READ,
    "edit_content_plan": CHANGE,
    "revise_content_plan": CHANGE,
    "resolve_content_plan_revision": CHANGE,
    # Reviews and decisions
    "get_workflow_review": READ,
    "request_workflow_changes": CHANGE_WORLD,
    "revise_capture_proposal": CHANGE,
    "discard_workflow_review": CHANGE_SAME,
    # Approval can deliver to GitHub, send email or switch on ads.
    "approve_workflow_run": CHANGE_WORLD_SAME,
    # Paid ads
    "list_paid_ads_proposals": READ,
    "approve_paid_ads_proposal": CHANGE_WORLD_SAME,
    "discard_paid_ads_proposal": CHANGE_SAME,
    # Email campaigns
    "get_outreach_campaign": READ,
    "revise_email_campaign": CHANGE,
    "approve_email_campaign_revision": CHANGE_WORLD_SAME,
    "discard_email_campaign_revision": CHANGE_WORLD_SAME,
    # X
    "read_x_drafts": READ,
    "save_x_draft": CHANGE,
    "preview_x_post": ADD,
    "publish_x_post": ADD_WORLD,
    "prepare_x_media_upload": ADD,
    "read_x_bookmarks": READ_WORLD,
    "read_x_likes": READ_WORLD,
    "read_x_feed": READ_WORLD,
    "read_x_lists": READ_WORLD,
    "read_x_list": READ_WORLD,
    "read_x_user_posts": READ_WORLD,
    "follow_x_accounts": ADD_WORLD_SAME,
    "unfollow_x_accounts": CHANGE_WORLD_SAME,
    "create_x_list": ADD_WORLD,
    "add_x_list_members": ADD_WORLD_SAME,
    "remove_x_list_members": CHANGE_WORLD_SAME,
    # LinkedIn
    "read_linkedin_drafts": READ,
    "save_linkedin_draft": CHANGE,
    "preview_linkedin_post": ADD,
    "publish_linkedin_post": ADD_WORLD,
    "queue_linkedin_posts": ADD_WORLD_SAME,
    "read_linkedin_queue": READ,
    "remove_from_linkedin_queue": CHANGE_SAME,
    "read_linkedin_inbox": READ,
    # Project files
    "list_project_files": READ,
    "read_project_file": READ,
    "search_project_files": READ,
    "get_project_file_history": READ,
    "commit_project_changes": CHANGE,
    "revert_project_commit": CHANGE,
    # Integrations
    "list_integrations": READ,
    "get_integration": READ,
    "prepare_project_connection": ADD,
    "start_integration_connection": ADD,
    "start_integration_connections": ADD,
    "connect_google_ads": ADD_WORLD_SAME,
    "refresh_google_ads_connection": ADD_WORLD_SAME,
    "set_code_repositories": CHANGE_SAME,
    "disconnect_integration": CHANGE_WORLD_SAME,
}


def apply_tool_annotations(server: MCPServer) -> None:
    """Give every registered tool its hints; refuse a tool that has none."""
    missing = []
    for tool in server._tool_manager.list_tools():
        annotations = TOOL_ANNOTATIONS.get(tool.name)
        if annotations is None:
            missing.append(tool.name)
        else:
            tool.annotations = annotations.model_copy()
    if missing:
        raise RuntimeError(f"MCP tools without hints in TOOL_ANNOTATIONS: {', '.join(missing)}")
