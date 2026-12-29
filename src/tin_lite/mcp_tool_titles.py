"""The human-readable title of every tool on Tin's MCP server.

Clients show the title in tool pickers and approval prompts, and directories read it from the
public server card. A new tool needs a line here: `apply_tool_titles` refuses to start a
server with an untitled tool, so a missing title fails tests rather than reaching a client.
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

TOOL_TITLES = {
    # Billing
    "get_project_spending": "Read project spending",
    "estimate_workflow_run": "Estimate a run's cost",
    "quote_workflow_run": "Quote a run",
    "get_run_charge": "Read a run's charge",
    "set_project_spending_limits": "Set spending limits",
    "create_billing_checkout": "Open a billing checkout",
    "list_billing_payments": "List billing payments",
    "enroll_billing_test": "Enable paid runs for testing",
    # Work board (Tin team)
    "list_work": "List work items",
    "add_work": "Add a work item",
    "update_work": "Update a work item",
    "list_work_streams": "List a client's streams",
    "set_work_status": "Set a stream step's status",
    "set_stream_owner": "Change a stream's owner",
    "log_work": "Log finished work",
    "read_log": "Read a project's log",
    "list_ops_issues": "List Tin's open issues",
    "snooze_ops_issue": "Snooze an issue",
    # Brand, authors and style
    "get_brand_guide": "Prepare a brand capture",
    "get_brand": "Read the brand guide",
    "list_project_authors": "List authors",
    "select_project_member_author": "Choose a member as author",
    "save_project_author": "Save an author",
    "get_writing_style_guide": "Start a writing style capture",
    # People
    "list_people": "List people",
    "add_people": "Add people",
    "tag_people": "Tag people",
    "list_leads": "List leads",
    "get_lead": "Read a lead",
    "update_leads": "Change leads",
    "add_to_campaign": "Add leads to a campaign",
    "remove_from_campaign": "Take leads out of a campaign",
    "import_leads": "Import leads",
    "list_replies": "List campaign replies",
    "list_campaigns": "List campaigns",
    "get_campaign": "Read a campaign",
    "create_campaign": "Make a campaign",
    "update_campaign": "Change a campaign",
    "update_sequence": "Change a campaign's sequence",
    "connection_request_results": "Read connection request results",
    "get_person": "Read a person",
    "update_person": "Correct a person",
    "add_person_note": "Add a note about a person",
    "delete_person_note": "Delete a note about a person",
    "forget_person": "Forget a person",
    "send_connection_requests": "Send LinkedIn connection requests",
    "cancel_connection_request": "Cancel a connection request",
    # Content
    "get_content_draft_sources": "Choose a content brief",
    "get_content_delivery_settings": "Read content delivery settings",
    "save_content_delivery_settings": "Save content delivery settings",
    "retry_content_delivery": "Retry content delivery",
    "read_content_plan": "Read a content plan",
    "stop_content_plan": "Stop a content plan",
    "edit_content_plan": "Edit a content plan",
    "revise_content_plan": "Revise a content plan",
    "resolve_content_plan_revision": "Apply or discard a plan revision",
    # Website
    "list_website_changes": "List website changes",
    "approve_website_change": "Approve a website change",
    "decline_website_change": "Decline a website change",
    "preflight_website_change": "Preview a website change",
    "get_protected_paths": "Read protected pages",
    "set_protected_paths": "Set protected pages",
    # Decisions and films
    "list_open_decisions": "List open decisions",
    "get_film": "Read a film",
    "prepare_file_upload": "Upload files to a project",
    "decide_film": "Decide on a film version",
    # Intelligence and profiles
    "read_intel_stories": "Read intelligence stories",
    "get_official_profiles": "Read official profiles",
    "set_official_profiles": "Save official profiles",
    # Projects
    "list_projects": "List projects",
    "list_workspaces": "List workspaces",
    "create_personal_project": "Create your personal project",
    "create_project": "Create a project",
    "delete_project": "Delete a project",
    "get_started": "Get started",
    "record_onboarding_picks": "Record onboarding picks",
    # Private workflow packages
    "get_workflow_authoring_guide": "Read the workflow authoring guide",
    "validate_workflow_package": "Validate a workflow package",
    "inspect_workflow_candidate": "Inspect a workflow candidate",
    "qualify_workflow_package": "Qualify a workflow package",
    "evaluate_workflow_case": "Run a qualification case",
    "activate_workflow_package": "Activate a workflow package",
    "archive_private_workflow": "Archive a private workflow",
    # Workflows and runs
    "list_workflows": "List workflows",
    "get_workflow": "Read a workflow",
    "start_workflow": "Start a workflow",
    "list_project_workflows": "List saved workflows",
    "get_code_workflow_setup": "Read a code workflow's setup",
    "create_project_workflow": "Save a workflow",
    "update_project_workflow": "Update a saved workflow",
    "set_project_workflow_paused": "Pause or resume a schedule",
    "archive_project_workflow": "Archive a saved workflow",
    "start_project_workflow": "Start a saved workflow",
    "list_slack_channels": "List Slack channels",
    "set_summary_destinations": "Set where run summaries post",
    "list_activity": "List recent activity",
    "list_project_runs": "List runs",
    "get_run": "Read a run",
    "get_run_usage": "Read a run's usage",
    "read_run_output": "Read a run's output",
    "compare_run_output": "Compare a run's output",
    "get_run_output_resolution": "Read an output conflict decision",
    "resolve_run_output": "Resolve an output conflict",
    "stop_procedure": "Stop a run",
    "stop_organic_audit": "Stop an organic audit",
    "stop_organic_system": "Stop the organic traffic system",
    "stop_keyword_plan": "Stop a keyword plan",
    "send_project_task_message": "Message a project task",
    # Reviews
    "get_workflow_review": "Read a review",
    "request_workflow_changes": "Request changes",
    "revise_capture_proposal": "Revise a capture proposal",
    "discard_workflow_review": "Discard a review",
    "approve_workflow_run": "Approve a review",
    # Paid ads
    "stop_paid_ads_assessment": "Stop a paid ads assessment",
    "stop_paid_ads_launch": "Stop a Google Ads launch",
    "stop_paid_ads_monitor": "Stop a Google Ads check",
    "list_paid_ads_proposals": "List Google Ads proposals",
    "approve_paid_ads_proposal": "Apply a Google Ads proposal",
    "discard_paid_ads_proposal": "Discard a Google Ads proposal",
    # Email outreach
    "get_outreach_campaign": "Read an email campaign",
    "revise_email_campaign": "Revise an email campaign",
    "approve_email_campaign_revision": "Approve a campaign revision",
    "discard_email_campaign_revision": "Discard a campaign revision",
    "stop_email_campaign": "Stop an email campaign",
    # X
    "read_x_drafts": "Read an X draft",
    "save_x_draft": "Save an X draft",
    "preview_x_post": "Preview an X post",
    "publish_x_post": "Publish an X post",
    "prepare_x_media_upload": "Upload media for an X draft",
    "read_x_bookmarks": "Read X bookmarks",
    "read_x_likes": "Read X likes",
    "read_x_feed": "Read the X feed",
    "follow_x_accounts": "Follow X accounts",
    "unfollow_x_accounts": "Unfollow X accounts",
    "create_x_list": "Create an X List",
    "read_x_lists": "List X Lists",
    "add_x_list_members": "Add accounts to an X List",
    "remove_x_list_members": "Remove accounts from an X List",
    "read_x_list": "Read an X List",
    "read_x_user_posts": "Read an X account's posts",
    # LinkedIn
    "read_linkedin_drafts": "Read a LinkedIn draft",
    "save_linkedin_draft": "Save a LinkedIn draft",
    "preview_linkedin_post": "Preview a LinkedIn post",
    "publish_linkedin_post": "Publish a LinkedIn post",
    "queue_linkedin_posts": "Queue LinkedIn posts",
    "read_linkedin_queue": "Read the LinkedIn queue",
    "remove_from_linkedin_queue": "Remove from the LinkedIn queue",
    "read_linkedin_inbox": "Read the LinkedIn inbox",
    # Project files
    "list_project_files": "List project files",
    "read_project_file": "Read a project file",
    "search_project_files": "Search project files",
    "get_project_file_history": "Read a file's history",
    "commit_project_changes": "Commit project file changes",
    "revert_project_commit": "Undo the latest file commit",
    # Integrations and analytics
    "list_integrations": "List integrations",
    "prepare_project_connection": "Set up an API connection",
    "get_integration": "Read an integration",
    "start_integration_connection": "Connect an integration",
    "start_integration_connections": "Connect several integrations",
    "disconnect_integration": "Disconnect an integration",
    "connect_google_ads": "Connect Google Ads",
    "refresh_google_ads_connection": "Recheck the Google Ads link",
    "set_code_repositories": "Set code repositories",
    "get_site_analytics": "Read site analytics",
    "get_analytics_install": "Install Tin Analytics",
    "request_indexing": "Request Google indexing",
    "get_indexing_requests": "Read indexing requests",
    "read_console": "Read Bing or Business Hub",
    "console_action": "Act in Bing Webmaster",
    "get_console_job": "Read console jobs",
}


def apply_tool_titles(server: MCPServer) -> None:
    """Give every registered tool its title; refuse a tool that has none."""
    missing = []
    for tool in server._tool_manager.list_tools():
        title = TOOL_TITLES.get(tool.name)
        if title is None:
            missing.append(tool.name)
        else:
            tool.title = title
    if missing:
        raise RuntimeError(f"MCP tools without a title in TOOL_TITLES: {', '.join(missing)}")
