from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from tin_lite.auth import AuthContext
from tin_lite.mcp_server import (
    MCP_SCOPE,
    ClerkOAuthTokenVerifier,
    _mcp_input_schema,
    _mcp_workflow,
    create_mcp_app,
)

VALID_CREDENTIAL = "valid-oauth-token"  # noqa: S105


class FakeOAuthAuth:
    async def authenticate_oauth_token(self, token: str) -> AuthContext | None:
        if token != VALID_CREDENTIAL:
            return None
        return AuthContext(
            clerk_user_id="user_Agent123",
            token_type="oauth_token",  # noqa: S106
            scopes=frozenset({MCP_SCOPE}),
            client_id="client_codex",
            expires_at=1_800_000_000,
            resource="https://tin.test/mcp",
        )


@pytest.mark.asyncio
async def test_clerk_oauth_token_maps_to_mcp_access_token() -> None:
    verifier = ClerkOAuthTokenVerifier(FakeOAuthAuth(), resource="https://tin.test/mcp")

    rejected = await verifier.verify_token("wrong")
    accepted = await verifier.verify_token(VALID_CREDENTIAL)

    assert rejected is None
    assert accepted is not None
    assert accepted.subject == "user_Agent123"
    assert accepted.client_id == "client_codex"
    assert accepted.scopes == [MCP_SCOPE]
    assert accepted.resource == "https://tin.test/mcp"


@pytest.mark.asyncio
async def test_mcp_publishes_discovery_and_rejects_anonymous_calls() -> None:
    settings = SimpleNamespace(
        switchboard_public_url="https://tin.test",
        clerk_frontend_api_url="https://clerk.tin.test",
    )
    _, app = create_mcp_app(
        settings=settings,
        auth=FakeOAuthAuth(),
        runtime=lambda: SimpleNamespace(),
    )
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="https://tin.test",
        ) as client:
            metadata = await client.get("/.well-known/oauth-protected-resource/mcp")
            anonymous = await client.post(
                "/mcp",
                headers={"Origin": "https://client.example"},
                json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
            )

    assert metadata.status_code == 200
    assert metadata.json()["resource"] == "https://tin.test/mcp"
    assert metadata.json()["authorization_servers"] == ["https://clerk.tin.test"]
    assert MCP_SCOPE in metadata.json()["scopes_supported"]
    assert anonymous.status_code == 401
    assert anonymous.headers["www-authenticate"].startswith("Bearer ")
    assert anonymous.headers["access-control-allow-origin"] == "*"
    assert "WWW-Authenticate" in anonymous.headers["access-control-expose-headers"]


@pytest.mark.asyncio
async def test_mcp_exposes_personal_project_bootstrap_explicitly() -> None:
    settings = SimpleNamespace(
        switchboard_public_url="https://tin.test",
        clerk_frontend_api_url="https://clerk.tin.test",
        billing_enabled=True,
    )
    server, _ = create_mcp_app(
        settings=settings,
        auth=FakeOAuthAuth(),
        runtime=lambda: SimpleNamespace(),
    )

    tools = await server.list_tools()

    assert "create_personal_project" in {tool.name for tool in tools}
    assert "list_workspaces" in {tool.name for tool in tools}
    assert "create_project" in {tool.name for tool in tools}
    assert "approve_workflow_run" in {tool.name for tool in tools}
    assert "record_onboarding_picks" in {tool.name for tool in tools}
    assert "start_integration_connections" in {tool.name for tool in tools}
    assert "set_code_repositories" in {tool.name for tool in tools}
    assert "revise_email_campaign" in {tool.name for tool in tools}
    assert "approve_email_campaign_revision" in {tool.name for tool in tools}
    assert "discard_email_campaign_revision" in {tool.name for tool in tools}
    assert "list_project_workflows" in {tool.name for tool in tools}
    assert "create_project_workflow" in {tool.name for tool in tools}
    assert "update_project_workflow" in {tool.name for tool in tools}
    assert "start_project_workflow" in {tool.name for tool in tools}
    assert "read_run_output" in {tool.name for tool in tools}
    assert "compare_run_output" in {tool.name for tool in tools}
    assert "resolve_run_output" in {tool.name for tool in tools}
    assert "get_run_output_resolution" in {tool.name for tool in tools}
    assert "stop_organic_audit" in {tool.name for tool in tools}
    assert "stop_keyword_plan" in {tool.name for tool in tools}
    assert {
        "read_content_plan",
        "edit_content_plan",
        "revise_content_plan",
        "resolve_content_plan_revision",
    } <= {tool.name for tool in tools}
    assert "stop_content_plan" in {tool.name for tool in tools}
    assert not {
        "list_technical_fix_sources",
        "get_technical_fix_source",
        "preflight_technical_fix",
        "stop_technical_fix",
    } & {tool.name for tool in tools}
    assert "stop_organic_system" in {tool.name for tool in tools}
    assert "stop_procedure" in {tool.name for tool in tools}
    assert "delete_project" in {tool.name for tool in tools}
    deletion = next(tool for tool in tools if tool.name == "delete_project")
    assert "confirm_name" in deletion.description
    assert "personal" in deletion.description
    assert "get_run_usage" in {tool.name for tool in tools}
    assert {
        "get_project_spending",
        "quote_workflow_run",
        "estimate_workflow_run",
        "get_run_charge",
        "set_project_spending_limits",
        "create_billing_checkout",
        "list_billing_payments",
        "enroll_billing_test",
    } <= {tool.name for tool in tools}
    assert "get_writing_style_guide" in {tool.name for tool in tools}
    assert "get_content_draft_sources" in {tool.name for tool in tools}
    assert "send_project_task_message" in {tool.name for tool in tools}
    # A page's address comes from its plan; nobody saves a route for a kind of page.
    assert "save_page_route" not in {tool.name for tool in tools}
    assert {
        "get_content_delivery_settings",
        "save_content_delivery_settings",
        "retry_content_delivery",
    } <= {tool.name for tool in tools}
    assert {"get_workflow_review", "request_workflow_changes"} <= {tool.name for tool in tools}
    assert "set_project_hidden" not in {tool.name for tool in tools}
    project_list = next(tool for tool in tools if tool.name == "list_projects")
    assert "include_hidden" not in project_list.input_schema.get("properties", {})
    assert "start_integration_connections" in {tool.name for tool in tools}
    assert {
        "inspect_workflow_candidate",
        "qualify_workflow_package",
        "evaluate_workflow_case",
    } <= {tool.name for tool in tools}
    assert {"get_brand_guide", "get_brand"} <= {tool.name for tool in tools}
    assert {
        "read_x_drafts",
        "read_x_bookmarks",
        "read_x_likes",
        "read_x_feed",
        "follow_x_accounts",
        "unfollow_x_accounts",
        "create_x_list",
        "read_x_lists",
        "add_x_list_members",
        "remove_x_list_members",
        "read_x_list",
        "read_x_user_posts",
        "save_x_draft",
        "preview_x_post",
        "publish_x_post",
        "prepare_x_media_upload",
        "prepare_file_upload",
        "read_linkedin_drafts",
        "save_linkedin_draft",
        "preview_linkedin_post",
        "publish_linkedin_post",
        "queue_linkedin_posts",
        "read_linkedin_queue",
        "remove_from_linkedin_queue",
    } <= {tool.name for tool in tools}
    assert {
        "list_website_changes",
        "list_open_decisions",
        "approve_website_change",
        "decline_website_change",
        "get_protected_paths",
        "set_protected_paths",
        "get_official_profiles",
        "set_official_profiles",
        "preflight_website_change",
    } <= {tool.name for tool in tools}
    profiles = next(tool for tool in tools if tool.name == "get_official_profiles")
    assert profiles.annotations.read_only_hint is True
    assert "revise_capture_proposal" in {tool.name for tool in tools}
    assert "discard_workflow_review" in {tool.name for tool in tools}
    assert {"list_project_authors", "save_project_author", "select_project_member_author"} <= {
        tool.name for tool in tools
    }
    authors = next(tool for tool in tools if tool.name == "list_project_authors")
    assert authors.annotations.read_only_hint is True
    save_author = next(tool for tool in tools if tool.name == "save_project_author")
    assert "expected_version" in save_author.input_schema["required"]
    assert "link_to_me" in save_author.input_schema["properties"]
    assert "member_clerk_user_id" not in save_author.input_schema["properties"]
    style_guide = next(tool for tool in tools if tool.name == "get_writing_style_guide")
    assert "author_id" in style_guide.input_schema["properties"]
    people = {
        "list_people",
        "get_person",
        "update_person",
        "add_person_note",
        "delete_person_note",
        "forget_person",
        "send_connection_requests",
    }
    assert people <= {tool.name for tool in tools}
    forget = next(tool for tool in tools if tool.name == "forget_person")
    assert forget.annotations.destructive_hint is True
    assert "confirm_name" in forget.input_schema["required"]
    send = next(tool for tool in tools if tool.name == "send_connection_requests")
    assert {"person_ids", "request_id"} <= set(send.input_schema["required"])
    assert {"get_site_analytics", "get_analytics_install"} <= {tool.name for tool in tools}
    assert {"request_indexing", "get_indexing_requests"} <= {tool.name for tool in tools}
    assert {"read_console", "console_action", "get_console_job"} <= {tool.name for tool in tools}
    assert "read_linkedin_inbox" in {tool.name for tool in tools}
    assert {
        "list_work",
        "add_work",
        "update_work",
        "list_work_streams",
        "set_work_status",
        "set_stream_owner",
        "log_work",
        "read_log",
        "list_ops_issues",
        "snooze_ops_issue",
    } <= {tool.name for tool in tools}
    update_work = next(tool for tool in tools if tool.name == "update_work")
    assert "confirm" in update_work.description and "log_work" in update_work.description
    read_log = next(tool for tool in tools if tool.name == "read_log")
    assert read_log.annotations.read_only_hint is True
    assert len(tools) == 170
    assert "refund_billing_payment" not in {tool.name for tool in tools}
    start = next(tool for tool in tools if tool.name == "start_workflow")
    assert "instruction and title are only for project.task" in start.description
    assert "request_id" in start.description
    for tool in tools:
        if tool.name in {
            "get_run_usage",
            "inspect_workflow_candidate",
            "qualify_workflow_package",
        }:
            assert tool.annotations.read_only_hint is True


def test_mcp_workflow_contract_omits_bound_project_and_accepts_key_or_uuid() -> None:
    workflow = SimpleNamespace(id=uuid4(), key="research.deep_dive")
    schema = _mcp_input_schema(
        {
            "input_schema": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "project_id": {"type": "string", "format": "uuid"},
                    "depth": {"type": "string"},
                },
                "required": ["project_id", "depth"],
            }
        }
    )

    assert "project_id" not in schema["properties"]
    assert schema["required"] == ["depth"]
    assert _mcp_workflow([workflow], "research.deep_dive") is workflow
    assert _mcp_workflow([workflow], str(workflow.id)) is workflow
    with pytest.raises(ToolError, match="UUID or key"):
        _mcp_workflow([workflow], "missing.workflow")


def test_server_instructions_open_with_the_offer_and_the_one_message_rule() -> None:
    from tin_lite.mcp_server import SERVER_INSTRUCTIONS

    # Claude Code keeps the first 4,096 characters of a server's instructions; stay well under.
    assert len(SERVER_INSTRUCTIONS) < 3500
    opening = SERVER_INSTRUCTIONS[:512]  # Codex prioritizes the first 512 characters
    assert "First turn:" in opening and "ask\nfor a go-ahead before calling anything" in opening
    assert "Every business gets its own project" in opening
    assert "get_started(project_id)" in opening
    text = " ".join(SERVER_INSTRUCTIONS.split())  # phrases may wrap across lines
    # Two founder-facing fields, treated apart: quote as given, relay in the agent's words.
    assert "`quote` is Tin's own words" in text
    assert "`relay` is a list of facts" in text
    assert "Never quote a relay item, and never paraphrase a quote." in text
    assert "`tell_the_founder` is the two joined for older clients" in text
    assert "word for word" not in text
    assert "`context/<slug>.md`" in text
    assert "never open files they did not name" in text
    assert "Guess how the founder sees the project" in text
    assert "default to side and signups" in text
    # The error legend sits inside what clients keep, with every code Tin's tools use.
    legend = text[text.index("Tool errors start with a code") :]
    for code in ("forbidden", "not_found", "invalid", "conflict", "not_ready", "internal"):
        assert code in legend
    assert "refuses growth.onboarding" not in text
    assert "ONE open question" not in text
    assert "A to D" not in text


def test_get_started_steps_carry_the_onboarding_detail() -> None:
    """The onboarding steps moved out of the server instructions live in get_started."""
    import ast
    import inspect

    from tin_lite import mcp_server

    tree = ast.parse(inspect.getsource(mcp_server))
    texts = "\n".join(
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    )
    for phrase in (
        "start_workflow's meanwhile",
        "never open files they did not name",
        "What do you want Tin to take on?",
        "AskUserQuestion in Claude Code, request_user_input in Codex",
        "set up whole systems",
        "default to side and signups",
        "Ask for mailbox access only for selected work that needs it",
    ):
        assert phrase in texts, phrase


def test_missing_founder_answers_become_stated_defaults() -> None:
    from tin_lite.mcp_server import FOUNDER_DEFAULTS, _assumed_line, _founder_answers_missing

    assert _founder_answers_missing({"priority": "unknown"}) == ["priority", "outcome"]
    assert _founder_answers_missing({"priority": "main", "outcome": "launch"}) == []
    assert FOUNDER_DEFAULTS == {"priority": "side", "outcome": "signups"}
    line = _assumed_line(dict(FOUNDER_DEFAULTS))
    assert line.startswith("I set this up as a serious side project aiming for more signups.")
    assert "tell me and I will adjust" in line
    assert _assumed_line({"outcome": "launch"}).startswith(
        "I set this up as a project aiming for a launch"
    )


def test_posthog_mcp_analytics_installs_without_touching_the_tool_contract(monkeypatch) -> None:
    import asyncio

    import posthog.mcp

    from tin_lite.analytics import Analytics, PersonEmails
    from tin_lite.mcp_server import install_posthog_mcp_analytics

    calls: list[tuple] = []
    monkeypatch.setattr(posthog.mcp, "instrument", lambda *args: calls.append(args))
    server = object()
    assert install_posthog_mcp_analytics(server, SimpleNamespace(posthog_api_key=None)) is None
    client = install_posthog_mcp_analytics(
        server, SimpleNamespace(posthog_api_key="phc_test", posthog_host="https://eu.i.posthog.com")
    )
    try:
        assert client is not None and calls and calls[0][0] is server and calls[0][1] is client
        options = calls[0][2]
        # No injected `context` argument, no virtual feedback tool, no duplicate exceptions.
        assert options.context is False and options.collect_feedback is False
        assert options.enable_exception_autocapture is False
        # No access token outside a request.
        assert asyncio.run(options.identify(None, None)) is None
        assert options.event_properties(None, None)["source"] == "tin-lite"
    finally:
        client.shutdown()

    # With a signed-in caller, the person carries their Clerk primary email.
    async def fetch(user_id: str) -> str:
        return f"{user_id}@example.com"

    monkeypatch.setattr(
        "tin_lite.mcp_server.get_access_token", lambda: SimpleNamespace(subject="user_1")
    )
    monkeypatch.setattr("tin_lite.analytics._current", Analytics("phc_test"))
    client = install_posthog_mcp_analytics(
        server, SimpleNamespace(posthog_api_key="phc_test"), PersonEmails(fetch)
    )
    try:
        identity = asyncio.run(calls[-1][2].identify(None, None))
        assert identity.distinct_id == "user_1"
        assert identity.properties == {"clerk_user_id": "user_1", "email": "user_1@example.com"}
    finally:
        client.shutdown()
