from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from tin_lite import (
    ai_visibility_panel,
    ai_visibility_run,
    awesome_submit,
    campaign_run,
    connection_collection,
    content_draft,
    content_plan,
    content_plan_agent,
    content_plan_editorial,
    content_refresh,
    content_repository_delivery,
    crm_sync,
    growth_onboarding,
    growth_plan,
    growth_report,
    hubspot_handover,
    intel_daily,
    intel_judge,
    intel_sources_seed,
    intel_world,
    linkedin_campaign,
    linkedin_connections_export,
    linkedin_engagers,
    linkedin_feed_store,
    linkedin_inbox_store,
    linkedin_listening,
    linkedin_messages_store,
    linkedin_posts,
    linkedin_profile_viewers,
    linkedin_requests,
    linkedin_slots,
    meeting_tasks,
    organic_system,
    paid_ads,
    paid_ads_launch,
    paid_ads_monitor,
    payment_recovery,
    people_icp,
    people_rate,
    rb2b,
    style_capture,
    technical_fix,
    website_change,
    weekly_update,
    x_draft,
    x_feedback,
    x_posts,
    x_style,
)
from tin_lite.agent_harness import ANTIGRAVITY, AgentSelection
from tin_lite.character_design import MODEL_ROUTE as CHARACTER_MODEL_ROUTE
from tin_lite.code_storage import CodeStorage
from tin_lite.db import Database
from tin_lite.domain import (
    CODEX_PROCEDURE_EXECUTOR,
    CONTENT_DIAGRAM_WORKFLOW_NAME,
    CREATIVE_CHARACTER_WORKFLOW_NAME,
    CREATIVE_PRODUCT_DEMO_WORKFLOW_NAME,
    EMAIL_CAMPAIGN_WORKFLOW_NAME,
    EMAIL_SHORTLIST_PATH,
    EMAIL_SHORTLIST_WORKFLOW_NAME,
    GROWTH_ONBOARDING_PLAN_PATH,
    GROWTH_ONBOARDING_PLAN_WORKFLOW_NAME,
    MEMORY_INDEX_PATH,
    PRODUCT_AUDIT_PATH_TEMPLATE,
    PRODUCT_CODE_MAP_WORKFLOW_NAME,
    PRODUCT_DEEP_DIVE_WORKFLOW_NAME,
    PROJECT_MEMORY_WORKFLOW_NAME,
    PROJECT_TASK_WORKFLOW_NAME,
    QA_PRODUCT_AUDIT_WORKFLOW_NAME,
    QA_SIGNUP_WALKTHROUGH_WORKFLOW_NAME,
    RESEARCH_DEEP_DIVE_PATH,
    RESEARCH_DEEP_DIVE_WORKFLOW_NAME,
    SCAN_REPORT_WORKFLOW_NAME,
    SIGNUP_WALKTHROUGH_PATH_TEMPLATE,
    SITE_HEALTH_WORKFLOW_NAME,
    VISIBILITY_AUDIT_WORKFLOW_NAME,
    WEEKLY_BRIEF_WORKFLOW_NAME,
    WORKFLOW_NAME,
)
from tin_lite.integrations import (
    ADS_PROVIDER,
    AGENT_TRAFFIC_PROVIDER,
    ATTIO_PROVIDER,
    GITHUB_PROVIDER,
    GITHUB_USER_PROVIDER,
    GOOGLE_WORKSPACE_PROVIDER,
    GSC_PROVIDER,
    HUBSPOT_PROVIDER,
    LINKEDIN_POSTING_PROVIDER,
    POSTHOG_PROVIDER,
    STRIPE_PROVIDER,
    IntegrationRequirement,
    parse_integration_requirements,
)
from tin_lite.keyword_plan import (
    KEY as KEYWORD_KEY,
)
from tin_lite.keyword_plan import (
    ROUTE_KEY as KEYWORD_ROUTE_KEY,
)
from tin_lite.keyword_plan_v9 import (
    INSTRUCTIONS as KEYWORD_INSTRUCTIONS,
)
from tin_lite.keyword_plan_v9 import (
    POLICY as KEYWORD_POLICY,
)
from tin_lite.keyword_plan_v9 import (
    SCHEMAS as KEYWORD_SCHEMAS,
)
from tin_lite.model_providers import ModelCapability, ModelRoute, ProviderName
from tin_lite.organic_audit import AUDIT_KEY, AUDIT_POLICY, MARKETS
from tin_lite.organic_audit_ai import ai_contract, ai_schemas
from tin_lite.page_assets import AssetPolicy
from tin_lite.procedure_documents import AGENT_REVISION
from tin_lite.procedures import (
    BROWSER_SANDBOX_PROFILE,
    CODE_MAP_SECTION,
    EMAIL_SHORTLIST_VALIDATOR,
    FEATURE_MAP_SECTION,
    IDENTITY_REUSE_ACTIVE,
    INTEL_MAX_BYTES,
    INTEL_NOTES_VALIDATOR,
    INTEL_REPORT_VALIDATOR,
    INTEL_SCOPES,
    ISOLATED_SANDBOX_PROFILE,
    MAX_PROCEDURE_PULL_REQUEST_BYTES,
    MAX_PROCEDURE_PULL_REQUEST_FILES,
    MEMORY_SECTION_PARENT,
    MEMORY_SECTION_VALIDATOR,
    OPEN_SANDBOX_EGRESS,
    PRODUCT_AUDIT_VALIDATOR,
    SIGNUP_WALKTHROUGH_VALIDATOR,
    STUDIO_SANDBOX_PROFILE,
    TIN_DIAGRAM_BRANDED_VALIDATOR,
    CodexProcedureSource,
    GitHubPullRequestProcedure,
    GitHubRepositoryWorkspace,
    OutputSection,
    ProjectSkillDependency,
    SandboxProfile,
    TestIdentityPolicy,
)
from tin_lite.public_workflows import PublicMCPExposure, load_public_workflows
from tin_lite.studio import STUDIO_VOICES
from tin_lite.studio_contracts import (
    DEMO_VIDEO_MEDIA_TYPE,
    DEMO_VIDEO_VALIDATOR,
    MAX_DEMO_VIDEO_BYTES,
)
from tin_lite.system_wiki import SystemWikiRef
from tin_lite.workflow_diagrams import (
    DiagramEdge,
    DiagramNode,
    WorkflowDiagram,
    validate_presentation,
)
from tin_lite.workflow_inputs import validate_input_schema
from tin_lite.workflow_prerequisites import (
    WorkflowPrerequisite,
    parse_workflow_prerequisites,
    validate_prerequisite_graph,
)
from tin_lite.writing_style import STYLE_PATH

REGISTRY_REPO_ID = "registry/workflows"
START_HERE_SYSTEM = "start-here"
ORGANIC_TRAFFIC_SYSTEM = "organic-traffic"
# The stored system ID stays "cold-outreach"; only its name changed.
OUTREACH_SYSTEM = "cold-outreach"
PRODUCT_QA_SYSTEM = "product-qa"
CREATIVE_STUDIO_SYSTEM = "creative-studio"
PAID_ADS_SYSTEM = "paid-ads"
# The stored system ID stays "x"; only its name changed.
SOCIAL_SYSTEM = "x"
LINKEDIN_SYSTEM = "linkedin"
COMPETITORS_SYSTEM = "competitors"
REVENUE_SYSTEM = "revenue"
DESIGN_MD_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000001")
PROJECT_MEMORY_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000002")
SCAN_REPORT_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000003")
VISIBILITY_AUDIT_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000004")
PROJECT_TASK_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000006")
WEEKLY_BRIEF_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000007")
RESEARCH_DEEP_DIVE_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000008")
SITE_HEALTH_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000010")
EMAIL_SHORTLIST_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000011")
EMAIL_CAMPAIGN_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000012")
QA_SIGNUP_WALKTHROUGH_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000013")
CONTENT_DIAGRAM_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000014")
PRODUCT_CODE_MAP_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000015")
PRODUCT_DEEP_DIVE_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000016")
QA_PRODUCT_AUDIT_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000017")
GROWTH_ONBOARDING_PLAN_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000034")
GROWTH_ONBOARDING_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000035")
ORGANIC_AUDIT_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000020")
CREATIVE_CHARACTER_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000029")
CREATIVE_PRODUCT_DEMO_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000022")
PAID_ADS_ASSESSMENT_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000040")
PAID_ADS_LAUNCH_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000041")
PAID_ADS_MONITOR_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000042")
AWESOME_SUBMIT_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000043")
PAYMENT_RECOVERY_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000046")
# Numbers below were used by built-ins that later left the catalog. Their rows still exist in
# deployed databases, and the boot-time sync refuses to bind a number to a different key, so a
# new built-in must take a fresh number above the highest ever used, never fill a gap.
# content.plan 1.0.0's planning agent (content_plan_agent).
CONTENT_PLAN_RESEARCH_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000047")
# Write today's blog post from the news (codex_procedures/content.blog_post). 48 and 49 are
# held by branches that already ran on staging, whose database keeps their rows.
BLOG_POST_WORKFLOW_ID = UUID("00000000-0000-4000-8000-000000000050")
BLOG_POST_KEY = "content.blog_post"
RETIRED_BUILTIN_WORKFLOW_IDS = {
    UUID("00000000-0000-4000-8000-000000000018"): "strategy.prescribe",
    UUID("00000000-0000-4000-8000-000000000019"): "strategy.wildcards",
    UUID("00000000-0000-4000-8000-000000000021"): "creative.character_agent",
    UUID("00000000-0000-4000-8000-000000000026"): "creative.character_direct",
    # The paid ads keys moved from growth.paid_ads_* to ads.* on 2026-09-22; the published
    # rows keep their numbers, so the ads.* built-ins took fresh ones.
    UUID("00000000-0000-4000-8000-000000000037"): "growth.paid_ads_assessment",
    UUID("00000000-0000-4000-8000-000000000038"): "growth.paid_ads_launch",
    UUID("00000000-0000-4000-8000-000000000039"): "growth.paid_ads_monitor",
    # content.generate writes every page and website.change puts it on the site; these left
    # the codebase on 2026-10-15 (migration 070 archives their rows).
    UUID("00000000-0000-4000-8000-000000000005"): "content.answer_page",
    UUID("00000000-0000-4000-8000-000000000009"): "content.public_article",
    UUID("00000000-0000-4000-8000-000000000028"): "organic.technical_fix",
    UUID("00000000-0000-4000-8000-000000000036"): "content.deliver",
    # A second campaign workflow that lived on a branch for a day (staging only); its run is
    # outreach.linkedin_campaign 2.0.0 (migration 121 archives the row).
    UUID("3d9a1c64-52be-4f0a-8c1e-7b6f2d4a9e15"): "outreach.campaigns",
}


@dataclass(frozen=True)
class WorkflowSystem:
    id: str
    name: str
    display_order: int


WORKFLOW_SYSTEMS = (
    WorkflowSystem(
        id=START_HERE_SYSTEM,
        name="Start here",
        display_order=0,
    ),
    WorkflowSystem(
        id=ORGANIC_TRAFFIC_SYSTEM,
        name="Organic traffic system",
        display_order=1,
    ),
    WorkflowSystem(
        id=OUTREACH_SYSTEM,
        name="Outreach",
        display_order=2,
    ),
    WorkflowSystem(
        id=PRODUCT_QA_SYSTEM,
        name="Product QA system",
        display_order=3,
    ),
    WorkflowSystem(
        id=CREATIVE_STUDIO_SYSTEM,
        name="Creative studio",
        display_order=4,
    ),
    WorkflowSystem(
        id=PAID_ADS_SYSTEM,
        name="Paid ads system",
        display_order=5,
    ),
    WorkflowSystem(id=SOCIAL_SYSTEM, name="Social", display_order=6),
    WorkflowSystem(id=COMPETITORS_SYSTEM, name="Competitors", display_order=7),
    WorkflowSystem(id=REVENUE_SYSTEM, name="Revenue system", display_order=8),
    WorkflowSystem(id=LINKEDIN_SYSTEM, name="LinkedIn", display_order=9),
)
WORKFLOW_SYSTEM_IDS = frozenset(item.id for item in WORKFLOW_SYSTEMS)


@dataclass(frozen=True)
class HumanReviewPolicy:
    reason: str
    review_label: str
    defer_label: str
    summary: str
    queue_clause: str
    revision_adapter: str | None = None

    def definition(self) -> dict[str, Any]:
        return {
            "eligible": True,
            "reason": self.reason,
            "review_label": self.review_label,
            "defer_label": self.defer_label,
            "summary": self.summary,
            "queue_clause": self.queue_clause,
            **({"revision_adapter": self.revision_adapter} if self.revision_adapter else {}),
        }


STYLE_CAPTURE_REVIEW_POLICY = HumanReviewPolicy(
    reason="Future drafts follow this guide.",
    review_label="Review guide",
    defer_label="Not now",
    summary=(
        "Your writing style guide is ready. Approve it to save it for future drafts; "
        "until then your current guide stays in place."
    ),
    queue_clause="Writing style guide ready to review",
)

# content.plan 1.1.0: a program's first plan waits for approval before anything drafts from
# it. Later batches and revision previews don't (db.create_run); a revision has its own apply.
CONTENT_PLAN_REVIEW_POLICY = HumanReviewPolicy(
    reason="Tin drafts from this plan every week.",
    review_label="Review plan",
    defer_label="Not now",
    summary=(
        "Your content plan is ready. Check which page serves each target, then approve it to "
        "start drafting; nothing is drafted until you do."
    ),
    queue_clause="Content plan ready to review",
)

PUBLIC_ARTICLE_REVIEW_POLICY = HumanReviewPolicy(
    reason="Produces a public-facing article draft.",
    review_label="Review article",
    defer_label="Not now",
    summary=(
        "Your public article draft is ready. Review the claims and copy before Tin marks the "
        "workflow complete; otherwise it stays safely on hold."
    ),
    queue_clause="Public article draft ready to finish",
    revision_adapter="content-revision.v1",
)

CONTENT_REFRESH_REVIEW_POLICY = HumanReviewPolicy(
    reason="Changes the title, snippet or opening copy of a live page.",
    review_label="Review refresh",
    defer_label="Not now",
    summary=(
        "A refresh of one of your pages is ready. Compare each current line with the proposed "
        "one; after you approve, Tin changes exactly those lines in your site's source."
    ),
    queue_clause="Page refresh ready to review",
)

# Emre's v2 organic map: content.generate is the one workflow that writes copy, so this one
# stays registered for pinned runs and saved schedules but leaves discovery.
RETIRED_CONTENT_KEYS = frozenset({content_refresh.KEY})

# content.generate 1.9.0 drafts three kinds of plan item. The article keeps the planned-content
# policy above; an answer page and a page refresh each get their own review wording, and all
# three take feedback as a revision of the same document.
CONTENT_KIND_REVIEW_POLICIES = {
    content_plan.ANSWER: HumanReviewPolicy(
        reason="Produces a public page that answers one buyer question.",
        review_label="Review answer page",
        defer_label="Not now",
        summary=content_draft.KIND_REVIEW[content_plan.ANSWER],
        queue_clause="Answer page ready to review",
        revision_adapter="content-revision.v1",
    ),
    content_plan.REFRESH: HumanReviewPolicy(
        reason="Changes the title, snippet or opening copy of a live page.",
        review_label="Review refresh",
        defer_label="Not now",
        summary=content_draft.KIND_REVIEW[content_plan.REFRESH],
        queue_clause="Page refresh ready to review",
        revision_adapter="content-revision.v1",
    ),
}

GROWTH_ONBOARDING_REVIEW_POLICY = HumanReviewPolicy(
    reason="Tin sets up only the systems the founder picked, with the tools they connected.",
    review_label="Set it up",
    defer_label="Not now",
    summary=(
        "The plan is ready. Say what Tin should take on, connect what it needs, then continue."
    ),
    queue_clause="Growth plan waiting for your pick",
)
PAID_ADS_LAUNCH_REVIEW_POLICY = HumanReviewPolicy(
    reason="Creates or changes things in the founder's Google Ads account.",
    review_label="Approve",
    defer_label="Not now",
    summary=(
        "The Google Ads step is ready: the exact campaign or the tracking setup Tin will "
        "carry out. Nothing happens in Google Ads until you approve it."
    ),
    queue_clause="Google Ads step ready for your approval",
)
AWESOME_SUBMIT_REVIEW_POLICY = HumanReviewPolicy(
    reason="Opens pull requests or issues on other people's lists from the founder's account.",
    review_label="Approve & send",
    defer_label="Not now",
    summary=(
        "The exact awesome-list submissions are ready: each line, where it goes and the pull "
        "request text. Nothing is sent from your GitHub account until you approve."
    ),
    queue_clause="Awesome list submissions ready to send",
)
WEEKLY_UPDATE_REVIEW_POLICY = HumanReviewPolicy(
    reason=weekly_update.REVIEW_REASON,
    review_label="Approve & post",
    defer_label="Not now",
    summary=weekly_update.REVIEW_SUMMARY,
    queue_clause=weekly_update.REVIEW_QUEUE_CLAUSE,
)
PAYMENT_RECOVERY_REVIEW_POLICY = HumanReviewPolicy(
    reason="Sends email to your customers from your mailbox.",
    review_label="Approve & send",
    defer_label="Not now",
    summary=(
        "The exact failed-payment emails are ready, one per customer, with why each was "
        "written that way. Nothing is sent until you approve."
    ),
    queue_clause="Failed-payment emails ready to send",
)
EMAIL_CAMPAIGN_REVIEW_POLICY = HumanReviewPolicy(
    reason="Sends email to external recipients.",
    review_label="Approve & start",
    defer_label="Not now",
    summary=(
        "Your exact email campaign snapshot is ready. Nothing will be sent until you approve it."
    ),
    queue_clause="Email campaign ready to send",
)

CHARACTER_REVIEW_POLICY = HumanReviewPolicy(
    reason="Produces a brand character intended for public content.",
    review_label="Review character",
    defer_label="Not now",
    summary=(
        "Your character is ready. Look at it before Tin marks the workflow complete; "
        "otherwise it stays safely on hold."
    ),
    queue_clause="Character ready to finish",
)

DEMO_VIDEO_REVIEW_POLICY = HumanReviewPolicy(
    reason="Produces a public-facing product video.",
    review_label="Review video",
    defer_label="Not now",
    summary=(
        "Your demo video is ready. Watch it before Tin marks the workflow complete; "
        "otherwise it stays safely on hold."
    ),
    queue_clause="Demo video ready to finish",
)

CONTENT_DIAGRAM_REVIEW_POLICY = HumanReviewPolicy(
    reason="Produces a figure intended for public content.",
    review_label="Review diagram",
    defer_label="Not now",
    summary=(
        "Your diagram is ready. Review its meaning and labels before Tin marks the workflow "
        "complete; otherwise it stays safely on hold."
    ),
    queue_clause="Diagram ready to finish",
)


@dataclass(frozen=True)
class BuiltinWorkflow:
    id: UUID
    key: str
    title: str
    description: str
    executor: str
    version_label: str
    uses_system_wiki: bool = False
    review_policy: HumanReviewPolicy | None = None
    kind: str = "workflow"
    input_schema: dict[str, Any] | None = None
    procedure: CodexProcedureSource | None = None
    integration_requirements: tuple[IntegrationRequirement, ...] = ()
    model_route: ModelRoute | None = None
    schedule_modes: tuple[str, ...] = ("on_demand", "daily", "weekly")
    # The cadence a new setup starts with; the founder can still choose another or none.
    default_schedule: dict[str, Any] | None = None
    system: str | None = None
    presentation: WorkflowDiagram | None = None
    prerequisites: tuple[WorkflowPrerequisite, ...] = ()
    # Agents run it through the MCP; the product UI does not list it in the catalog.
    agent_only: bool = False
    public_mcp: PublicMCPExposure | None = None
    # A failed scheduled run starts once more on its own, whatever the cause, as long as it
    # delivered nothing (activities._auto_retry_after_failure). For daily jobs whose day is
    # lost otherwise. Service policy, not part of the pinned definition.
    retry_failed_scheduled_runs: bool = False

    @property
    def definition_path(self) -> str:
        return f"workflows/{self.key}.json"

    @property
    def definition(self) -> dict[str, Any]:
        definition, _files = self.definition_and_resource_files()
        return definition

    def definition_and_resource_files(self) -> tuple[dict[str, Any], dict[str, bytes]]:
        if (self.executor == CODEX_PROCEDURE_EXECUTOR) != (self.procedure is not None):
            raise ValueError(
                "codex.procedure workflows must declare exactly one procedure source package"
            )
        definition: dict[str, Any] = {
            "key": self.key,
            "version": self.version_label,
            "title": self.title,
            "description": self.description,
            "executor": self.executor,
            "kind": self.kind,
            "schedule_modes": list(self.schedule_modes),
            "input_schema": self.input_schema
            or {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "project_id": {"type": "string", "format": "uuid"},
                },
                "required": ["project_id"],
            },
        }
        if self.review_policy is not None:
            definition["human_review"] = self.review_policy.definition()
        if self.default_schedule is not None:
            if self.default_schedule.get("cadence") not in self.schedule_modes:
                raise ValueError(f"workflow {self.key} defaults to a cadence it does not allow")
            definition["default_schedule"] = dict(self.default_schedule)
        if self.system is not None:
            if self.system not in WORKFLOW_SYSTEM_IDS:
                raise ValueError(f"workflow {self.key} references unknown system {self.system}")
            definition["system"] = self.system
        if self.agent_only:
            definition["agent_only"] = True
        if self.presentation is not None:
            definition["presentation"] = {"flow": self.presentation.definition()}
        if self.integration_requirements:
            definition["integration_requirements"] = [
                requirement.definition() for requirement in self.integration_requirements
            ]
        if self.prerequisites:
            definition["prerequisites"] = [item.definition() for item in self.prerequisites]
        if self.model_route is not None:
            definition["model_route"] = {
                "key": self.model_route.key,
                "provider": self.model_route.provider.value,
                "model": self.model_route.model,
                "capabilities": sorted(item.value for item in self.model_route.capabilities),
            }
        resources: dict[str, bytes] = {}
        if self.key == connection_collection.KEY:
            definition["collection_policy"] = dict(connection_collection.POLICY_V2)
        if self.key == style_capture.KEY:
            definition["style_policy"] = dict(style_capture.POLICY)
            definition["style_instructions"] = style_capture.INSTRUCTIONS
            definition["style_schema"] = style_capture.MODEL_SCHEMA
            # 1.2.0: the founder's coding agent can revise the waiting proposal, and approval
            # binds its exact content. Runs pinned to 1.1.0 lack this and keep their rules.
            definition["proposal_revision"] = AGENT_REVISION
        if self.key == x_draft.KEY:
            definition["x_draft_policy"] = dict(x_draft.POLICY)
        if self.key in {
            linkedin_listening.LISTEN_KEY,
            linkedin_requests.KEY,
            meeting_tasks.KEY,
            growth_report.KEY,
            ai_visibility_run.KEY,
        }:
            # Tin starts these: when it publishes a post, when requests are approved, when it
            # files a call, or when tin.computer's form asks for a report.
            definition["public_discovery"] = False
        if self.key == x_feedback.KEY:
            definition["public_discovery"] = False
            definition["x_feedback_contract"] = {
                "policy": x_feedback.POLICY,
                "instructions": x_feedback.INSTRUCTIONS,
                "schema": x_feedback.SCHEMA,
            }
        if self.key == x_style.KEY:
            definition["x_style_policy"] = dict(x_style.POLICY)
            definition["x_style_instructions"] = x_style.INSTRUCTIONS
            definition["x_style_schema"] = x_style.MODEL_SCHEMA
        if self.key == organic_system.KEY:
            definition["organic_system_policy"] = dict(organic_system.POLICY)
        if self.key == growth_onboarding.KEY:
            definition["growth_onboarding_policy"] = dict(growth_onboarding.POLICY)
        if self.key == growth_plan.KEY:
            definition["plan_policy"] = dict(growth_plan.POLICY)
            definition["plan_routes"] = growth_plan.route_definitions()
            definition["plan_contract_sha256"] = growth_plan.contract_digest()
            definition["output_path"] = GROWTH_ONBOARDING_PLAN_PATH
        if self.key == paid_ads.KEY:
            definition["paid_ads_policy"] = dict(paid_ads.POLICY)
            definition["paid_ads_routes"] = paid_ads.route_definitions()
            definition["paid_ads_contract_sha256"] = paid_ads.contract_digest()
        if self.key == paid_ads_launch.KEY:
            definition["paid_ads_launch_policy"] = dict(paid_ads_launch.POLICY)
            definition["paid_ads_launch_routes"] = paid_ads_launch.route_definitions()
            definition["paid_ads_launch_contract_sha256"] = paid_ads_launch.contract_digest()
        if self.key == paid_ads_monitor.KEY:
            definition["paid_ads_monitor_policy"] = dict(paid_ads_monitor.POLICY)
            definition["paid_ads_monitor_routes"] = paid_ads_monitor.route_definitions()
            definition["paid_ads_monitor_contract_sha256"] = paid_ads_monitor.contract_digest()
        if self.key in RETIRED_CONTENT_KEYS:
            # content.generate drafts answer pages and page refreshes from the content plan.
            # Pinned runs and saved schedules keep running these at their revisions; new setups,
            # the organic system and discovery no longer offer them.
            definition["public_discovery"] = False
        if self.key == content_draft.KEY:
            definition[content_draft.KINDS_FIELD] = list(content_plan.KINDS)
            definition["human_review_kinds"] = {
                kind: policy.definition() for kind, policy in CONTENT_KIND_REVIEW_POLICIES.items()
            }
        if self.key == intel_world.KEY:
            # Tin's own feed on the operator's host project: never offered to founders.
            definition["public_discovery"] = False
            definition["intel_policy"] = dict(intel_world.POLICY)
            resources[intel_world.SOURCES_PATH] = (
                Path(__file__).resolve().parent / "intel_sources" / "world.json"
            ).read_bytes()
        if self.key == intel_daily.KEY:
            definition["intel_policy"] = dict(intel_daily.POLICY)
        if self.key in intel_judge.SCOPES:
            # Only its intelligence parent starts it.
            definition["public_discovery"] = False
        if self.key == weekly_update.WRITER_KEY:
            # Only client.weekly_update starts it, as its writer.
            definition["public_discovery"] = False
        if self.key == content_plan_agent.RESEARCH_KEY:
            # Only content.plan starts it, as its planning step.
            definition["public_discovery"] = False
            definition["portfolio_schema"] = content_plan_agent.PORTFOLIO_JSON_SCHEMA_V2
        if self.key == content_plan.KEY:
            definition["content_policy"] = dict(content_plan_editorial.POLICY)
            definition["content_instructions"] = content_plan_editorial.INSTRUCTIONS
            definition["content_schema"] = content_plan_editorial.MODEL_SCHEMA
        if self.key == AUDIT_KEY:
            definition["audit_policy"] = dict(AUDIT_POLICY)
            definition["audit_instructions"] = dict(ai_contract(AUDIT_POLICY["version"]))
            definition["audit_schemas"] = dict(ai_schemas(AUDIT_POLICY["version"]))
        if self.key == KEYWORD_KEY:
            definition["keyword_policy"] = dict(KEYWORD_POLICY)
            definition["keyword_instructions"] = dict(KEYWORD_INSTRUCTIONS)
            definition["keyword_schemas"] = dict(KEYWORD_SCHEMAS)
        if self.procedure is not None:
            procedure, resources = self.procedure.materialize(
                self.key, definition.get("integration_requirements")
            )
            definition["procedure"] = procedure
            identity = procedure.get("identity", {})
            if (identity.get("create") or identity.get("reuse", "none") != "none") and not any(
                requirement.provider_key == GOOGLE_WORKSPACE_PROVIDER
                for requirement in self.integration_requirements
            ):
                raise ValueError(
                    "procedures that use a test identity require the Google Workspace mailbox"
                )
        if self.key in {SITE_HEALTH_WORKFLOW_NAME, VISIBILITY_AUDIT_WORKFLOW_NAME}:
            # Site health is folded into website.change's audit source: saved configurations
            # and schedules keep running at their pinned revision, but new setups use the newer
            # workflow. The AI visibility audit is folded into the organic audit's buyer
            # questions.
            definition["public_discovery"] = False
        from tin_lite.native_skill_pins import suite_for_workflow

        suite = suite_for_workflow(self.key)
        if suite is not None:
            definition["native_skill_suite"] = suite
        return definition, resources

    def definition_with_wiki(self, system_wiki: SystemWikiRef) -> dict[str, Any]:
        definition = self.definition
        if self.uses_system_wiki:
            definition["system_wiki"] = {
                "repo_id": system_wiki.repo_id,
                "path": system_wiki.path,
                "commit_sha": system_wiki.commit_sha,
            }
        return definition

    def definition_and_files_with_wiki(
        self, system_wiki: SystemWikiRef
    ) -> tuple[dict[str, Any], dict[str, bytes]]:
        definition, resources = self.definition_and_resource_files()
        if self.uses_system_wiki:
            definition["system_wiki"] = {
                "repo_id": system_wiki.repo_id,
                "path": system_wiki.path,
                "commit_sha": system_wiki.commit_sha,
            }
        return definition, resources


BUILTIN_WORKFLOWS = (
    BuiltinWorkflow(
        id=UUID("00000000-0000-4000-8000-000000000027"),
        key=organic_system.KEY,
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "audit", "step", "Audit the site", "up to 100 pages, Search Console, AI answers"
                ),
                DiagramNode(
                    "keywords",
                    "step",
                    "Research buyer searches",
                    "DataForSEO and up to 40 Google results",
                ),
                DiagramNode(
                    "technical",
                    "step",
                    "Fix what the audit found",
                    "website.change, up to 30, each waits for you",
                ),
                DiagramNode(
                    "content", "step", "Plan the content", "roadmap saved, weekly drafts scheduled"
                ),
                DiagramNode(
                    "draft", "step", "Draft the next article", "a page refresh runs beside it"
                ),
                DiagramNode(
                    "review", "gate", "Approve the article", "the run waits for you, no timer"
                ),
                DiagramNode(
                    "delivery",
                    "surface",
                    "Pull request on your site",
                    "website.change, merged on commit to main",
                ),
                DiagramNode(
                    "report", "receipt", "System result", "RESULT.md in reports/organic-system"
                ),
            ),
            edges=(
                DiagramEdge("audit", "technical", "call", "if fixes are on"),
                DiagramEdge("audit", "content"),
                DiagramEdge("keywords", "content"),
                DiagramEdge("technical", "draft"),
                DiagramEdge("content", "draft"),
                DiagramEdge("draft", "review"),
                DiagramEdge("review", "draft", "signal", "request changes"),
                DiagramEdge("review", "delivery", "signal", "if GitHub is connected"),
                DiagramEdge("delivery", "report"),
            ),
        ),
        public_mcp=PublicMCPExposure(
            "start_organic_traffic_system", destructive=True, open_world=True
        ),
        title="Run the organic traffic system",
        description=(
            "Audit your website and research buyer searches, then save an editable content "
            "plan and draft its next article for review. With GitHub connected, website.change "
            "puts the approved article on the site: Tin merges its PR once your required checks "
            "pass when you approved it with commit to main, and otherwise leaves the PR for "
            "you; without GitHub its Markdown stays in Tin. Then draft the next planned "
            "article each week, one review at a time. Before new articles, refresh one "
            "existing page now and again each week. Each week, take a traffic snapshot and "
            "decide what every page needs before the refresh picks one. With GitHub connected, "
            "also fix what the audit found through website.change, in one pull request for "
            "you to merge. "
            "Never sends outreach."
        ),
        executor=organic_system.KEY,
        version_label="0.8.1",
        system=ORGANIC_TRAFFIC_SYSTEM,
        schedule_modes=("on_demand",),
        input_schema=organic_system.INPUT_SCHEMA,
    ),
    BuiltinWorkflow(
        id=content_repository_delivery.WEBSITE_CHANGE_ID,
        key=website_change.KEY,
        title="Change the website",
        description="Put approved changes on your website repository: an approved article or "
        "answer page, adapted to the site's own format at the address its plan gave it, with "
        "its wording kept; the technical fixes the latest audit found; the "
        "redirects and noindex changes your page decisions and site plan made; the copy fix "
        "planned from what people said about your product; Tin Analytics' line and request "
        "reporter, or taking them out again; or the blog index plan. Each fix, "
        "planned change or plan is a change you approve or decline once in Tin. What you "
        "approved publishes: Tin merges the pull request once your repository's required "
        "checks pass, then checks the live site. Anything else, a page whose wording Tin "
        "can't confirm, and any change to a protected page such as /sign-in or one you added "
        "to the project's protected pages, opens a pull request for you to merge. Deleting a "
        "page stays with you.",
        executor=CODEX_PROCEDURE_EXECUTOR,
        # 1.14.0: adds a self-referencing canonical to indexable pages that have none (the
        # audit's indexation.canonical_missing, organic-audit-v17).
        # 1.13.0: Tin Analytics (`source: analytics`), proposed at Set up and held to its
        # pieces by website_change_analytics. 1.12.0: entity data from the audit writes only
        # the profiles and company someone confirmed (official_profiles).
        version_label="1.14.0",
        system=ORGANIC_TRAFFIC_SYSTEM,
        schedule_modes=("on_demand",),
        # Agents start it for an approved change; the catalog has no picker for change rows.
        agent_only=True,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "source": {
                    "type": "string",
                    "enum": list(website_change.IMPLEMENTED_SOURCES),
                    "default": "content_draft",
                    "title": "Change source",
                    "description": "content_draft: one approved page (source_run_id). audit: "
                    "the technical fixes the latest organic audit found. planned: the "
                    "redirects and noindex changes page decisions made. feedback: the copy "
                    "fix the newest qa.feedback_to_fix run planned; approving it in Tin starts "
                    "this. analytics: an approved Tin Analytics change (change_id); approving "
                    "it in Tin starts this. blog_index: retired; kept for runs that pinned it. "
                    "Preview audit, planned and feedback with preflight_website_change.",
                },
                "change_id": {
                    "type": "string",
                    "default": "",
                    "pattern": r"^(|an_[0-9a-f]{20})$",
                    "title": "Approved analytics change",
                    "description": "For analytics: the change row the founder approved.",
                },
                "source_run_id": {
                    "type": "string",
                    "default": "",
                    "pattern": r"^(|[0-9a-f-]{36})$",
                    "title": "Approved page run",
                    "description": "For content_draft: an approved planned article or answer page.",
                },
                "expected_repository": {
                    "type": "string",
                    "minLength": 3,
                    "maxLength": 140,
                    "pattern": r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}$",
                    "title": "Website repository",
                },
                "repository_serves_site": {
                    "type": "boolean",
                    "default": False,
                    "title": "This repository serves the audited website",
                    "description": "For audit and planned: the member confirms the repository "
                    "builds the audited site.",
                },
                "finding_ids": {
                    "type": "array",
                    "title": "Only these findings",
                    "description": "For audit or planned: leave empty for every change.",
                    "items": {"type": "string", "pattern": "^oa_[0-9a-f]{20}$"},
                    "maxItems": technical_fix.BATCH_INPUT_SCHEMA["properties"]["finding_ids"][
                        "maxItems"
                    ],
                    "uniqueItems": True,
                    "default": [],
                },
                "decisions": {
                    "type": "array",
                    "title": "Decisions",
                    "description": "For audit: answers to preflight_website_change's "
                    "decisions_needed, each written finding_id=choice.",
                    "items": {"type": "string", "pattern": "^oa_[0-9a-f]{20}=.{1,500}$"},
                    "maxItems": technical_fix.BATCH_INPUT_SCHEMA["properties"]["decisions"][
                        "maxItems"
                    ],
                    "default": [],
                },
                "protected_paths": {
                    "type": "array",
                    "title": "Protected paths",
                    "description": "More site paths whose changes always wait for the "
                    "founder's merge, for this run only, on top of /sign-in, /sign-up, "
                    "/auth-complete and the project's protected pages (set_protected_paths).",
                    "items": {"type": "string", "pattern": website_change.PROTECTED_PATH_PATTERN},
                    "maxItems": website_change.MAX_PROTECTED_PATHS,
                    "uniqueItems": True,
                    "default": [],
                },
                "retry_run_id": {
                    "type": "string",
                    "default": "",
                    "pattern": r"^(|[0-9a-f-]{36})$",
                    "title": "Failed change to retry",
                    "description": "Internal retry context. A fresh attempt is a new "
                    "metered run; retrying a saved PR delivery does not use this input.",
                },
                "direction": {
                    "type": "string",
                    "default": "",
                    "maxLength": 2000,
                    "title": "Site instructions",
                    "description": "Optional site root or conventions. Does not authorize "
                    "changing the approved copy, the route or a protected path.",
                },
            },
            "required": ["project_id", "expected_repository"],
        },
        integration_requirements=(
            IntegrationRequirement(
                provider_key=GITHUB_PROVIDER,
                capabilities=(
                    "contents.read",
                    "contents.write",
                    "pull_requests.read",
                    "pull_requests.write",
                ),
                required=True,
            ),
        ),
        procedure=CodexProcedureSource(
            root=Path(__file__).resolve().parents[2] / "codex_procedures" / website_change.KEY,
            entry_skill="site-change",
            github_pull_request=GitHubPullRequestProcedure(
                receipt_path_template="website/changes/{run_id}.md",
                verification_commands=(content_repository_delivery.CHECK_COMMAND,),
                # site-fix-v5's file cap, for an audit run and a page alike; a page with its
                # figures and embeds needs more bytes than a technical batch.
                max_files=technical_fix.POLICY_MAX_FILES[technical_fix.BATCH_POLICY],
                max_bytes=2_000_000,
                site_repair_policy=technical_fix.BATCH_POLICY,
                allow_no_change=True,
            ),
        ),
    ),
    BuiltinWorkflow(
        id=UUID("00000000-0000-4000-8000-000000000031"),
        key=content_draft.KEY,
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "select",
                    "step",
                    "Pick the next plan item",
                    "next in plan order: article, answer or refresh",
                ),
                DiagramNode(
                    "write",
                    "step",
                    "Compare coverage, then draft",
                    "reads up to 12 pages, then always writes",
                ),
                DiagramNode(
                    "files",
                    "store",
                    "Draft in project Files",
                    "copy and generation notes, or an assessment",
                ),
                DiagramNode("review", "gate", "Approve the draft", "or keep it in Files, no timer"),
                DiagramNode(
                    "no_draft",
                    "ghost",
                    "Update target unreadable",
                    "assessment saved, closes without review",
                ),
                DiagramNode(
                    "pull_request", "surface", "Pull request", "left unmerged for you on GitHub"
                ),
                DiagramNode(
                    "commit",
                    "surface",
                    "Commit to main",
                    "a commit, or a PR Tin merges once checks pass",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Delivery receipt",
                    "PR number or commit, linked on the run",
                ),
            ),
            edges=(
                DiagramEdge("select", "write"),
                DiagramEdge("write", "files"),
                DiagramEdge("files", "review"),
                DiagramEdge("files", "no_draft"),
                DiagramEdge("review", "write", "signal", "request changes"),
                DiagramEdge("review", "pull_request", "signal", "approve and open PR"),
                DiagramEdge("review", "commit", "signal", "approve and publish"),
                DiagramEdge("pull_request", "receipt"),
                DiagramEdge("commit", "receipt"),
            ),
        ),
        public_mcp=PublicMCPExposure("start_content_draft", destructive=True, open_world=True),
        title="Draft planned content",
        description="Draft the next item in your content plan, in your style, after reading "
        "the pages that already cover it: a new article, an answer page for a buyer question AI "
        "assistants miss you on, or a refresh of an existing page's title, snippet and opening. "
        "Every item gets a draft for review, which shows the address the page will have. After "
        "approval an article or answer page goes to your site through website.change at that "
        "address, and a refresh changes exactly the approved lines. The roadmap stays "
        "unchanged.",
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.18.0",
        system=ORGANIC_TRAFFIC_SYSTEM,
        # A weekly occurrence drafts the next article in plan order and holds while an
        # earlier draft from the same program still waits for review.
        schedule_modes=("on_demand", "weekly"),
        review_policy=PUBLIC_ARTICLE_REVIEW_POLICY,
        prerequisites=(
            WorkflowPrerequisite(
                kind="artifact",
                level="required",
                path="content/plans/{program_id}/plan.json",
                producer=content_plan.KEY,
                reason="Choose an initialized content program to draft its next article.",
            ),
            WorkflowPrerequisite(
                kind="artifact",
                level="recommended",
                path=STYLE_PATH,
                producer=style_capture.KEY,
                reason="The writing guide shapes expression, not product facts.",
            ),
        ),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "program_id": {"type": "string", "format": "uuid", "title": "Content program"},
                "delivery": {
                    "type": "string",
                    "enum": ["program", "draft_only"],
                    "default": "program",
                    "title": "After review",
                    "description": "Use the program's saved delivery settings, "
                    "or keep this run draft-only.",
                },
                "item_id": {
                    "type": "string",
                    "pattern": "^(|[a-zA-Z0-9_-]{1,64})$",
                    "default": "",
                    "title": "Planned article",
                    "description": "Leave empty to draft the next article in plan order. "
                    "Set only for an explicit selection.",
                },
                "rewrite": {
                    "type": "boolean",
                    "default": False,
                    "title": "Write a new draft of this article",
                    "description": "Requires an explicit item_id. Earlier drafts stay unchanged.",
                },
                "plan_revision": {
                    "type": "string",
                    "pattern": "^(|[0-9a-f]{40})$",
                    "default": "",
                    "title": "Selected plan revision",
                    "description": "Selection metadata; omitted means the current plan.",
                },
                "direction": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Anything to add?",
                    "x-tin-ui": {"control": "textarea", "order": 40},
                },
            },
            "required": ["project_id", "program_id"],
        },
        procedure=CodexProcedureSource(
            root=Path(__file__).resolve().parents[2] / "codex_procedures" / content_draft.KEY,
            entry_skill="planned-content",
            output_path_template=content_draft.PATH_TEMPLATE,
            output_validator=content_draft.EDITORIAL_VALIDATOR,
            output_max_bytes=80_000,
            # An article's figures and embeds (page_assets), approved with its words.
            output_assets=AssetPolicy(max_files=12, max_bytes=2_000_000),
            project_skills=(
                ProjectSkillDependency(name="writing-style", path=STYLE_PATH, required=False),
            ),
        ),
    ),
    BuiltinWorkflow(
        id=content_refresh.WORKFLOW_ID,
        key=content_refresh.KEY,
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "pick",
                    "step",
                    "Pick the page from the audit",
                    "most impressions, each page 6 weeks apart",
                ),
                DiagramNode(
                    "draft",
                    "step",
                    "Propose the new lines",
                    "title, description, H1, opening, in Codex",
                ),
                DiagramNode(
                    "none_due",
                    "store",
                    "No page due this week",
                    "report in reports/content-refresh",
                ),
                DiagramNode(
                    "review",
                    "gate",
                    "Approve the new lines",
                    "PR, commit to main, or keep in Files",
                ),
                DiagramNode(
                    "apply",
                    "step",
                    "Change exactly those lines",
                    "finds each old text verbatim in the source",
                ),
                DiagramNode(
                    "pull_request", "surface", "Pull request", "left open for you to merge"
                ),
                DiagramNode("commit", "surface", "Commit to main", "on the default branch, no PR"),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Delivery receipt",
                    "later runs report clicks before and after",
                ),
            ),
            edges=(
                DiagramEdge("pick", "draft"),
                DiagramEdge("pick", "none_due", "call", "no page is due"),
                DiagramEdge("draft", "review"),
                DiagramEdge("review", "apply", "signal", "approved"),
                DiagramEdge("apply", "pull_request", "call", "if pull request"),
                DiagramEdge("apply", "commit", "call", "if commit to main"),
                DiagramEdge("pull_request", "receipt"),
                DiagramEdge("commit", "receipt"),
            ),
        ),
        title="Refresh an existing page",
        description=(
            "Retired: Draft planned content refreshes the pages your content plan schedules. "
            "Saved schedules keep running: pick the page from your latest audit with the most "
            "search impressions at stake: "
            "searchers see it near the top but rarely click, or it ranks just below the top "
            "results. Propose a new title, meta description and, where they miss the search, "
            "H1 and opening answer, in your positioning and voice. After you approve in "
            "Decisions, Tin changes exactly those lines in your site's source and follows your "
            "delivery setting. A page waits six weeks after a refresh goes live, and later "
            "runs report its clicks before and after."
        ),
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.1.0",
        system=ORGANIC_TRAFFIC_SYSTEM,
        schedule_modes=("on_demand", "weekly"),
        review_policy=CONTENT_REFRESH_REVIEW_POLICY,
        prerequisites=(
            WorkflowPrerequisite(
                kind="run",
                workflow="organic.audit",
                level="recommended",
                reason="The refresh picks its page from the latest audit's search findings.",
            ),
            WorkflowPrerequisite(
                kind="artifact",
                level="recommended",
                path=STYLE_PATH,
                producer=style_capture.KEY,
                reason="The writing guide shapes expression, not product facts.",
            ),
        ),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "direction": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Anything to add?",
                    "x-tin-ui": {"control": "textarea", "order": 40},
                },
            },
            "required": ["project_id"],
        },
        procedure=CodexProcedureSource(
            root=Path(__file__).resolve().parents[2] / "codex_procedures" / content_refresh.KEY,
            entry_skill="page-refresh",
            output_path_template=content_refresh.PATH_TEMPLATE,
            output_validator=content_refresh.VALIDATOR,
            output_max_bytes=40_000,
            project_skills=(
                ProjectSkillDependency(name="writing-style", path=STYLE_PATH, required=False),
            ),
        ),
    ),
    BuiltinWorkflow(
        id=UUID("00000000-0000-4000-8000-000000000030"),
        key=style_capture.KEY,
        public_mcp=PublicMCPExposure("start_style_capture", destructive=True, open_world=False),
        title="Capture writing style",
        description=(
            "Use your coding agent to select writing samples, or add samples here. "
            "Review the proposed voice guide in Decisions; your coding agent can revise it "
            "first. Once you approve it, future content uses it. Nothing is published."
        ),
        executor=style_capture.KEY,
        version_label="1.4.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "read",
                    "step",
                    "Read the selected samples",
                    "up to 8 samples in one 100 KB packet",
                ),
                DiagramNode(
                    "extract",
                    "step",
                    "Extract voice and preferences",
                    "one model call, keeps stated preferences",
                ),
                DiagramNode(
                    "proposal",
                    "store",
                    "Proposed guide in Files",
                    "style/proposals, current guide unchanged",
                ),
                DiagramNode(
                    "review", "gate", "Approve the guide", "binds the exact version you read"
                ),
                DiagramNode(
                    "guide",
                    "store",
                    "Writing guide in Files",
                    ".agents/skills/writing-style/SKILL.md",
                ),
                DiagramNode("discard", "ghost", "Discarded", "current guide stays in place"),
            ),
            edges=(
                DiagramEdge("read", "extract"),
                DiagramEdge("extract", "proposal"),
                DiagramEdge("proposal", "review"),
                DiagramEdge("review", "proposal", "signal", "your coding agent revises it"),
                DiagramEdge("review", "guide", "signal", "approved"),
                DiagramEdge("review", "discard", "signal", "discard"),
            ),
        ),
        review_policy=STYLE_CAPTURE_REVIEW_POLICY,
        schedule_modes=("on_demand",),
        model_route=style_capture.ROUTE,
        prerequisites=(
            WorkflowPrerequisite(
                kind="artifact",
                level="required",
                path="{source_path}",
                reason="Capture reads a user-selected writing sample packet from project Files.",
            ),
        ),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "author_id": {
                    "type": "string",
                    "format": "uuid",
                    "title": "Write as",
                    "description": "Optional project author. Omit for the shared project guide.",
                },
                "source_path": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 512,
                    "title": "Selected samples",
                    "description": "A style source packet in project Files.",
                    "x-tin-ui": {"control": "text", "order": 10},
                },
                "direction": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Anything to change?",
                    "description": "Optional new direction. Existing preferences are preserved.",
                    "x-tin-ui": {"control": "textarea", "order": 20},
                },
            },
            "required": ["project_id", "source_path"],
        },
    ),
    BuiltinWorkflow(
        id=x_feedback.WORKFLOW_ID,
        key=x_feedback.KEY,
        title="Revise X writing",
        description="Revise an X draft and remember clear writing preferences from feedback.",
        executor=x_feedback.KEY,
        version_label="1.2.0",
        system=SOCIAL_SYSTEM,
        schedule_modes=("on_demand",),
        agent_only=True,
        input_schema=x_feedback.INPUT_SCHEMA,
        model_route=x_feedback.ROUTE,
    ),
    BuiltinWorkflow(
        id=x_draft.WORKFLOW_ID,
        key=x_draft.KEY,
        title="Draft for X",
        description=(
            "Describe a product update. Tin sets up your voice if needed, then writes a draft."
        ),
        executor=x_draft.KEY,
        version_label="1.0.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "voice",
                    "step",
                    "Find your X voice guide",
                    "saved guide for your connected X account",
                ),
                DiagramNode(
                    "style", "step", "Learn your X voice first", "a Learn my X writing style run"
                ),
                DiagramNode(
                    "review", "gate", "Review the voice guide", "drafting waits until you approve"
                ),
                DiagramNode(
                    "compose", "step", "Write the posts", "one GPT-6 Sol call, 1 to 6 posts"
                ),
                DiagramNode(
                    "stopped", "ghost", "Stopped, no draft", "you discarded the voice guide"
                ),
                DiagramNode(
                    "draft",
                    "store",
                    "Draft in project Files",
                    "numbers and links come from sources",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Draft ready to edit",
                    "posting is a separate approved step",
                ),
            ),
            edges=(
                DiagramEdge("voice", "style", "call", "no guide, can learn"),
                DiagramEdge("voice", "compose", "call", "otherwise"),
                DiagramEdge("style", "review"),
                DiagramEdge("review", "compose", "signal", "approved"),
                DiagramEdge("review", "stopped", "signal", "discarded"),
                DiagramEdge("compose", "draft"),
                DiagramEdge("draft", "receipt"),
            ),
        ),
        system=SOCIAL_SYSTEM,
        schedule_modes=("on_demand",),
        input_schema=x_draft.INPUT_SCHEMA,
    ),
    BuiltinWorkflow(
        id=UUID("4ef1b9e9-5107-4ddc-9ce7-dde8a84e092c"),
        key=x_style.KEY,
        title="Learn my X writing style",
        description=(
            "Learn your voice from your own public X posts and replies, up to 50 spread across "
            "your history, together with any writing you supply. Review the proposed guide "
            "before future X drafts use it."
        ),
        executor=x_style.KEY,
        version_label="1.2.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "x",
                    "surface",
                    "Your public X posts",
                    "if connected: posts, replies, newest 150",
                ),
                DiagramNode(
                    "pick", "step", "Pick up to 50 samples", "spread out, plus writing you supply"
                ),
                DiagramNode(
                    "learn",
                    "step",
                    "Write the voice guide",
                    "one GPT-6 Sol call, never copies a post",
                ),
                DiagramNode(
                    "proposal",
                    "store",
                    "Proposal in project Files",
                    "style/proposals, current guide unchanged",
                ),
                DiagramNode(
                    "review", "gate", "Review the guide", "drafts keep the current guide until then"
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Saved X writing guide",
                    "future X drafts write in this voice",
                ),
            ),
            edges=(
                DiagramEdge("x", "pick"),
                DiagramEdge("pick", "learn"),
                DiagramEdge("learn", "proposal"),
                DiagramEdge("proposal", "review"),
                DiagramEdge("review", "receipt", "signal", "approved"),
            ),
        ),
        review_policy=STYLE_CAPTURE_REVIEW_POLICY,
        system=SOCIAL_SYSTEM,
        schedule_modes=("on_demand",),
        model_route=x_style.ROUTE,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "sample_source": {
                    "type": "string",
                    "enum": ["auto", "connected", "supplied"],
                    "default": "auto",
                    "title": "Learn from",
                    "description": (
                        "Auto learns from your connected public account and any samples or "
                        "file you supply, together. Choose one to use only that source."
                    ),
                },
                "supplied_samples": {
                    "type": "string",
                    "maxLength": 32000,
                    "default": "",
                    "title": "Your writing samples",
                    "description": "Optional; Auto uses it with your connected public X account.",
                    "x-tin-ui": {"control": "textarea", "order": 10},
                },
                "source_path": {
                    "type": "string",
                    "maxLength": 512,
                    "default": "",
                    "title": "Samples in project Files",
                },
                "account_id": {
                    "type": "string",
                    "pattern": "^(|[0-9]{1,19})$",
                    "default": "",
                    "title": "X account ID",
                    "description": "Optional for samples; connected sampling uses your account.",
                },
                "preferences": {
                    "type": "string",
                    "maxLength": 4000,
                    "default": "",
                    "title": "Writing preferences",
                    "x-tin-ui": {"control": "textarea", "order": 20},
                },
                "direction": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Anything to change?",
                    "x-tin-ui": {"control": "textarea", "order": 30},
                },
            },
            "required": ["project_id"],
        },
    ),
    BuiltinWorkflow(
        id=x_posts.WORKFLOW_ID,
        key=x_posts.KEY,
        title="Publish an approved X post",
        description="Publish the exact post and media confirmed through Tin's X preview.",
        executor=x_posts.KEY,
        version_label="1.0.0",
        schedule_modes=("on_demand",),
        system=SOCIAL_SYSTEM,
        agent_only=True,
        input_schema=x_posts.INPUT_SCHEMA,
    ),
    BuiltinWorkflow(
        id=linkedin_posts.WORKFLOW_ID,
        key=linkedin_posts.KEY,
        title="Publish an approved LinkedIn post",
        description=(
            "Publish the exact post and images confirmed through Tin's LinkedIn preview, "
            "as the connected account chosen for it."
        ),
        executor=linkedin_posts.KEY,
        version_label="1.0.0",
        schedule_modes=("on_demand",),
        system=LINKEDIN_SYSTEM,
        agent_only=True,
        input_schema=linkedin_posts.INPUT_SCHEMA,
    ),
    BuiltinWorkflow(
        id=linkedin_slots.WORKFLOW_ID,
        key=linkedin_slots.KEY,
        title="LinkedIn posting slots",
        description=(
            "Post your queued LinkedIn posts one at a time, in order, at the times you choose. "
            "Queue approved posts from a batch; a slot with nothing queued passes."
        ),
        executor=linkedin_slots.KEY,
        version_label="1.1.0",
        presentation=linkedin_slots.PRESENTATION,
        schedule_modes=("weekly",),
        default_schedule=linkedin_slots.DEFAULT_SCHEDULE,
        system=LINKEDIN_SYSTEM,
        input_schema=linkedin_slots.INPUT_SCHEMA,
        integration_requirements=(
            IntegrationRequirement(
                LINKEDIN_POSTING_PROVIDER, ("linkedin.posts.publish",), required=True
            ),
        ),
    ),
    BuiltinWorkflow(
        id=linkedin_listening.LISTEN_WORKFLOW_ID,
        key=linkedin_listening.LISTEN_KEY,
        title="Read a new LinkedIn post's results",
        description=(
            "Read a post Tin just published 1, 4, 24 and 72 hours after posting, and keep the "
            "numbers in social/linkedin/RESULTS.md. Tin starts it when it publishes the post."
        ),
        executor=linkedin_listening.LISTEN_KEY,
        version_label="1.0.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "post",
                    "store",
                    "The post Tin just published",
                    "its publish receipt, draft and account",
                ),
                DiagramNode(
                    "wait", "wait", "Wait for the next reading", "1, 4, 24 and 72 hours after"
                ),
                DiagramNode(
                    "linkedin",
                    "surface",
                    "The post on LinkedIn",
                    "impressions, reach, reactions, comments, shares",
                ),
                DiagramNode(
                    "files",
                    "store",
                    "Results in project Files",
                    "results.json and RESULTS.md, after each reading",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Listening receipt",
                    "stops early if the post is removed",
                ),
            ),
            edges=(
                DiagramEdge("post", "wait"),
                DiagramEdge("wait", "linkedin", "signal", "each reading"),
                DiagramEdge("linkedin", "files"),
                DiagramEdge("files", "receipt"),
            ),
        ),
        schedule_modes=("on_demand",),
        system=LINKEDIN_SYSTEM,
        agent_only=True,
        input_schema=linkedin_listening.LISTEN_INPUT_SCHEMA,
        # Listening reads through the posting connection, whose consent covers analytics.
        integration_requirements=(
            IntegrationRequirement(
                LINKEDIN_POSTING_PROVIDER, ("linkedin.posts.publish",), required=True
            ),
        ),
    ),
    BuiltinWorkflow(
        id=linkedin_listening.RESULTS_WORKFLOW_ID,
        key=linkedin_listening.RESULTS_KEY,
        title="Read LinkedIn results",
        description=(
            "Read every post from the last 30 days on your connected LinkedIn page, and the "
            "posts Tin published as you, with each account's followers, into "
            "social/linkedin/RESULTS.md. Page posts made on LinkedIn are picked up too. Each "
            "account's own numbers across all its posts (impressions, reach, engagement, page "
            "views, followers and the founder's profile views) go into one dated file a week "
            "under social/linkedin/analytics/, against the week before."
        ),
        executor=linkedin_listening.RESULTS_KEY,
        version_label="1.1.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "connection",
                    "store",
                    "Your LinkedIn connection",
                    "the page and profiles Tin posts as",
                ),
                DiagramNode(
                    "find",
                    "step",
                    "Find the posts to read",
                    "Tin's from the last 30 days, new page posts",
                ),
                DiagramNode(
                    "linkedin",
                    "surface",
                    "LinkedIn, through Zernio",
                    "post numbers, followers, account days, weeks",
                ),
                DiagramNode(
                    "views",
                    "store",
                    "Profile view counts",
                    "from each founder's profile viewers runs",
                ),
                DiagramNode(
                    "files",
                    "store",
                    "Results in project Files",
                    "RESULTS.md and one file a week per account",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Results receipt",
                    "posts and accounts read, new and removed",
                ),
            ),
            edges=(
                DiagramEdge("connection", "find"),
                DiagramEdge("find", "linkedin"),
                DiagramEdge("linkedin", "files"),
                DiagramEdge("views", "files"),
                DiagramEdge("files", "receipt"),
            ),
        ),
        schedule_modes=("on_demand", "daily"),
        default_schedule={"cadence": "daily", "local_time": "08:00"},
        system=LINKEDIN_SYSTEM,
        input_schema=linkedin_listening.RESULTS_INPUT_SCHEMA,
        # Listening reads through the posting connection, whose consent covers analytics.
        integration_requirements=(
            IntegrationRequirement(
                LINKEDIN_POSTING_PROVIDER, ("linkedin.posts.publish",), required=True
            ),
        ),
    ),
    BuiltinWorkflow(
        id=linkedin_engagers.WORKFLOW_ID,
        key=linkedin_engagers.KEY,
        title="People who engaged with your LinkedIn posts",
        description=(
            "Read your own LinkedIn posts from the last 90 days, or fewer, and your company "
            "page's, and everyone who reacted to or commented on them, keep each person in "
            "Leads with whether you're already connected, "
            "rate the new ones 0 to 100 against strategy/ICP.md, and list them best fit first in "
            "people/linkedin-engagers.csv. It asks nobody to connect: put the people who fit "
            "in a campaign for that. Rating can be off, or take in everyone in Leads not rated "
            "yet. Reads with your saved LinkedIn session, or a teammate's."
        ),
        executor=linkedin_engagers.KEY,
        version_label="1.10.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "session",
                    "store",
                    "Your saved LinkedIn session",
                    "or the account you picked, cloud reading on",
                ),
                DiagramNode(
                    "posts",
                    "surface",
                    "Read your posts",
                    "and your company page's, 90 days or fewer",
                ),
                DiagramNode(
                    "reactions",
                    "surface",
                    "Read who reacted and commented",
                    "ten at a time, pausing between pages",
                ),
                DiagramNode(
                    "people",
                    "store",
                    "Leads",
                    "name, headline, connected or not, the post",
                ),
                DiagramNode(
                    "score",
                    "step",
                    "Rate newcomers against your ICP",
                    "0 to 100, with a web search, unless turned off",
                ),
                DiagramNode(
                    "accepted",
                    "surface",
                    "Read who accepted",
                    "your connection requests, about once a day",
                ),
                DiagramNode(
                    "files",
                    "receipt",
                    "The list in project Files",
                    "people/linkedin-engagers.csv and a summary",
                ),
            ),
            edges=(
                DiagramEdge("session", "posts"),
                DiagramEdge("posts", "reactions"),
                DiagramEdge("reactions", "people"),
                DiagramEdge("people", "reactions", label="next page or post"),
                DiagramEdge("people", "score"),
                DiagramEdge("score", "accepted"),
                DiagramEdge("accepted", "files"),
            ),
        ),
        schedule_modes=("on_demand", "daily"),
        system=LINKEDIN_SYSTEM,
        input_schema=linkedin_engagers.INPUT_SCHEMA,
        model_route=people_icp.ROUTE,
        integration_requirements=(
            IntegrationRequirement(
                provider_key=connection_collection.PROVIDER,
                capabilities=(connection_collection.CAPABILITY,),
            ),
        ),
    ),
    BuiltinWorkflow(
        id=linkedin_profile_viewers.WORKFLOW_ID,
        key=linkedin_profile_viewers.KEY,
        title="People who viewed your LinkedIn profile",
        description=(
            "Read who viewed your LinkedIn profile, newest first, keep each person in Leads "
            "with whether you're already connected, rate the new ones 0 to 100 against "
            "strategy/ICP.md, and list them best fit first in people/linkedin-profile-viewers.csv. "
            "It asks nobody to connect: put the people who fit in a campaign for that. Rating "
            "can be off, or take in everyone in Leads not rated yet. Reads with your saved "
            "LinkedIn session, or a teammate's."
        ),
        executor=linkedin_profile_viewers.KEY,
        version_label="1.7.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "session",
                    "store",
                    "Your saved LinkedIn session",
                    "from Tin for Chrome, with cloud reading on",
                ),
                DiagramNode(
                    "viewers",
                    "surface",
                    "Read who viewed your profile",
                    "newest first, ten at a time, with pauses",
                ),
                DiagramNode(
                    "people",
                    "store",
                    "Leads",
                    "name, headline, connected, when they looked",
                ),
                DiagramNode(
                    "score",
                    "step",
                    "Rate newcomers against your ICP",
                    "0 to 100, with a web search, unless turned off",
                ),
                DiagramNode(
                    "ids",
                    "surface",
                    "Look up the people who fit",
                    "their LinkedIn profile ID, for a campaign",
                ),
                DiagramNode(
                    "accepted",
                    "surface",
                    "Read who accepted",
                    "your connection requests, about once a day",
                ),
                DiagramNode(
                    "withdraw",
                    "surface",
                    "Withdraw old requests",
                    "unanswered for three weeks, a few at a time",
                ),
                DiagramNode(
                    "files",
                    "receipt",
                    "The list in project Files",
                    "people/linkedin-profile-viewers.csv, a summary",
                ),
            ),
            edges=(
                DiagramEdge("session", "viewers"),
                DiagramEdge("viewers", "people"),
                DiagramEdge("people", "viewers", label="next page, until nobody new"),
                DiagramEdge("people", "score"),
                DiagramEdge("score", "ids", label="on your own LinkedIn"),
                DiagramEdge("ids", "accepted"),
                DiagramEdge("accepted", "withdraw"),
                DiagramEdge("withdraw", "files"),
                DiagramEdge("score", "files", label="on a teammate's, counting only"),
            ),
        ),
        schedule_modes=("on_demand", "daily"),
        default_schedule={"cadence": "daily", "local_time": "08:00"},
        system=LINKEDIN_SYSTEM,
        input_schema=linkedin_profile_viewers.INPUT_SCHEMA,
        model_route=people_icp.ROUTE,
        integration_requirements=(
            IntegrationRequirement(
                provider_key=connection_collection.PROVIDER,
                capabilities=(connection_collection.CAPABILITY,),
            ),
        ),
    ),
    BuiltinWorkflow(
        id=linkedin_connections_export.WORKFLOW_ID,
        key=linkedin_connections_export.KEY,
        title="Export your LinkedIn connections",
        description=(
            "Export your first-degree LinkedIn connections with their current company and "
            "position, which LinkedIn's own data export leaves out from December 2026. Reads "
            "your connections list and each connection's profile with your saved LinkedIn "
            "session, a hundred profiles a run, keeps everyone in Leads and writes "
            "people/linkedin-connections.csv in the columns of LinkedIn's Connections.csv. Run "
            "it daily until every profile is read; later runs read only your newest connections "
            "and catch job changes. Someone who connects with you after the first run counts in "
            "Leads as someone who engaged with you, not as an imported connection. Pick another "
            "project member's connected LinkedIn as the account to export theirs instead."
        ),
        executor=linkedin_connections_export.KEY,
        version_label="1.2.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "session",
                    "store",
                    "Your saved LinkedIn session",
                    "from Tin for Chrome, with cloud reading on",
                ),
                DiagramNode(
                    "list",
                    "surface",
                    "Read your connections",
                    "newest first, forty at a time, with pauses",
                ),
                DiagramNode(
                    "people",
                    "store",
                    "Leads",
                    "name, headline, when you connected",
                ),
                DiagramNode(
                    "profiles",
                    "surface",
                    "Read their profiles",
                    "current company and position, a hundred a run",
                ),
                DiagramNode(
                    "files",
                    "receipt",
                    "The export in project Files",
                    "people/linkedin-connections.csv, a summary",
                ),
            ),
            edges=(
                DiagramEdge("session", "list"),
                DiagramEdge("list", "people"),
                DiagramEdge("people", "list", label="next page, until it reaches known ones"),
                DiagramEdge("people", "profiles"),
                DiagramEdge("profiles", "people", label="never-read first, then the oldest"),
                DiagramEdge("profiles", "files"),
            ),
        ),
        schedule_modes=("on_demand", "daily"),
        default_schedule={"cadence": "daily", "local_time": "07:00"},
        system=LINKEDIN_SYSTEM,
        input_schema=linkedin_connections_export.INPUT_SCHEMA,
        integration_requirements=(
            IntegrationRequirement(
                provider_key=connection_collection.PROVIDER,
                capabilities=(connection_collection.CAPABILITY,),
            ),
        ),
    ),
    BuiltinWorkflow(
        id=linkedin_feed_store.WORKFLOW_ID,
        key=linkedin_feed_store.KEY,
        title="Save your LinkedIn feed",
        description=(
            "Save the posts your LinkedIn home feed shows you, for content work. Reads the first "
            "pages of your feed with your saved LinkedIn session, ten posts a page with pauses, "
            "and keeps each post's author, words, media, counts and why LinkedIn showed it. A "
            "post new to the project also gets its first comments and its first reactors. Each "
            "run writes the posts to social/linkedin/feed/ in Files as JSON, with a digest to "
            "read. Pick another project member's connected LinkedIn as the account to save "
            "their feed instead."
        ),
        executor=linkedin_feed_store.KEY,
        version_label="1.1.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "session",
                    "store",
                    "Your saved LinkedIn session",
                    "from Tin for Chrome, with cloud reading on",
                ),
                DiagramNode(
                    "feed",
                    "surface",
                    "Read your home feed",
                    "ten posts a page, with pauses",
                ),
                DiagramNode(
                    "posts",
                    "store",
                    "Feed posts",
                    "author, words, media, counts, why it showed",
                ),
                DiagramNode(
                    "details",
                    "surface",
                    "Read comments and reactors",
                    "new posts: first comments, first reactors",
                ),
                DiagramNode(
                    "files",
                    "receipt",
                    "The run's posts in project Files",
                    "social/linkedin/feed/, JSON and a digest",
                ),
            ),
            edges=(
                DiagramEdge("session", "feed"),
                DiagramEdge("feed", "posts"),
                DiagramEdge("posts", "feed", label="next pages, up to the run's pages"),
                DiagramEdge("posts", "details"),
                DiagramEdge("details", "posts", label="posts not read before"),
                DiagramEdge("posts", "files"),
            ),
        ),
        schedule_modes=("on_demand", "daily"),
        default_schedule={"cadence": "daily", "local_time": "08:00"},
        system=LINKEDIN_SYSTEM,
        input_schema=linkedin_feed_store.INPUT_SCHEMA,
        integration_requirements=(
            IntegrationRequirement(
                provider_key=connection_collection.PROVIDER,
                capabilities=(connection_collection.CAPABILITY,),
            ),
        ),
    ),
    BuiltinWorkflow(
        id=linkedin_inbox_store.WORKFLOW_ID,
        key=linkedin_inbox_store.KEY,
        title="Read your LinkedIn inbox",
        description=(
            "Read your recent LinkedIn inbox conversations and messages (last 14 days by "
            "default) with your saved LinkedIn session. Pages through active conversations with "
            "pauses, fetches messages for new or updated threads, keeps them in Postgres for "
            "MCP access (`read_linkedin_inbox`), and writes the window's conversations and "
            "messages to social/linkedin/inbox/ in Files as JSON and a Markdown digest. Pick "
            "another project member's connected LinkedIn as the account to read their inbox "
            "instead."
        ),
        executor=linkedin_inbox_store.KEY,
        version_label="1.0.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "session",
                    "store",
                    "Your saved LinkedIn session",
                    "from Tin for Chrome, with cloud reading on",
                ),
                DiagramNode(
                    "conversations",
                    "surface",
                    "List recent conversations",
                    "active threads in the window, with pauses",
                ),
                DiagramNode(
                    "inbox",
                    "store",
                    "Inbox conversations",
                    "participants, unread state, messages",
                ),
                DiagramNode(
                    "messages",
                    "surface",
                    "Read thread messages",
                    "new or updated conversations in the window",
                ),
                DiagramNode(
                    "files",
                    "receipt",
                    "Inbox in Files and MCP",
                    "social/linkedin/inbox/, JSON and digest",
                ),
            ),
            edges=(
                DiagramEdge("session", "conversations"),
                DiagramEdge("conversations", "inbox"),
                DiagramEdge("inbox", "conversations", label="older pages inside the window"),
                DiagramEdge("inbox", "messages"),
                DiagramEdge("messages", "inbox", label="threads with new activity"),
                DiagramEdge("inbox", "files"),
            ),
        ),
        schedule_modes=("on_demand", "daily"),
        default_schedule={"cadence": "daily", "local_time": "08:00"},
        system=LINKEDIN_SYSTEM,
        input_schema=linkedin_inbox_store.INPUT_SCHEMA,
        integration_requirements=(
            IntegrationRequirement(
                provider_key=connection_collection.PROVIDER,
                capabilities=(connection_collection.CAPABILITY,),
            ),
        ),
    ),
    BuiltinWorkflow(
        id=people_rate.WORKFLOW_ID,
        key=people_rate.KEY,
        title="Rate your people against your ICP",
        description=(
            "Rate everyone in Leads who visited your site or engaged with you on LinkedIn and "
            "has no current rating: their fit from 0 to 100 against strategy/ICP.md, with a web "
            "search, the same rating each visitor gets. Use it once your earlier visitors are in "
            "Leads, or, with `again`, after you change the ICP file. Your own ratings are kept. It "
            "goes on until everyone is rated. "
            "Or name a People tag to rate the people with it instead, such as second-degree "
            "connections pulled for a campaign. "
            "Lists whom it rated in people/ratings.md."
        ),
        executor=people_rate.KEY,
        version_label="1.4.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "people",
                    "store",
                    "Leads",
                    "visited, engaged or tagged, not yet rated",
                ),
                DiagramNode("icp", "store", "strategy/ICP.md", "the profiles to rate against"),
                DiagramNode("rate", "step", "Rate their fit", "each person, with a web search"),
                DiagramNode("files", "receipt", "Whom Tin rated, in Files", "people/ratings.md"),
            ),
            edges=(
                DiagramEdge("people", "rate"),
                DiagramEdge("icp", "rate"),
                DiagramEdge("rate", "files"),
            ),
        ),
        schedule_modes=("on_demand",),
        system=PRODUCT_QA_SYSTEM,
        agent_only=True,
        input_schema=people_rate.INPUT_SCHEMA,
        model_route=people_icp.ROUTE,
    ),
    BuiltinWorkflow(
        id=meeting_tasks.WORKFLOW_ID,
        key=meeting_tasks.KEY,
        title="File the tasks from a call",
        description=(
            "When Tin files a call from Circleback under meetings/<client>/, read it next to "
            "the client's company.md, last week of its log, its Work board and its streams, and "
            "put on the board what the call means: new tasks for the team (waiting ones for "
            "what the client owes), notes and changes on open items, each quoting the call. "
            "Tasks already on the board are not filed again. Items the call says are done and "
            "stream circles it says moved are listed for a person to confirm, not changed. "
            "What Tin did is written next to the call, <call>.tasks.md. Tin starts it for each "
            "call it files."
        ),
        executor=meeting_tasks.KEY,
        version_label="1.0.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode("call", "surface", "A call is filed", "by Circleback, under meetings/"),
                DiagramNode(
                    "context",
                    "store",
                    "What the team knows",
                    "company.md, log, Work board and streams",
                ),
                DiagramNode("read", "step", "Read the call", "one model call, Gemini 4 Neon"),
                DiagramNode(
                    "check",
                    "step",
                    "Check every answer",
                    "quoted from the call, never filed twice",
                ),
                DiagramNode("board", "receipt", "The client's Work board", "new tasks and notes"),
                DiagramNode(
                    "files",
                    "receipt",
                    "What Tin did, in Files",
                    "a .tasks.md file next to the call",
                ),
            ),
            edges=(
                DiagramEdge("call", "read"),
                DiagramEdge("context", "read"),
                DiagramEdge("read", "check"),
                DiagramEdge("check", "board"),
                DiagramEdge("check", "files", label="done items and circles to confirm"),
            ),
        ),
        schedule_modes=("on_demand",),
        agent_only=True,
        input_schema=meeting_tasks.INPUT_SCHEMA,
        model_route=meeting_tasks.ROUTE,
    ),
    BuiltinWorkflow(
        id=growth_report.WORKFLOW_ID,
        key=growth_report.KEY,
        title="Make a Growth Channel Report for a homepage lead",
        description=(
            "When a founder leaves their site and email on tin.computer, read their site and "
            "decide whether a report fits: any company that sells something does, a hackathon, "
            "event, placeholder site or large platform doesn't. If it fits, pick four "
            "competitors their "
            "buyers compare them with, read all five the same way (site, top search pages, "
            "Meta, LinkedIn and Google ad libraries, YouTube, LinkedIn posts, news and web "
            "searches), ask ChatGPT and Gemini eight buyer questions, rate every growth "
            "channel from 0 to 3 side by side, and email them a private report page that marks "
            "where competitors are ahead. Anyone else gets a short polite no. What Tin did is "
            "written to growth-channel-reports/requests/ in Files. Tin starts it for each "
            "request tin.computer sends."
        ),
        executor=growth_report.KEY,
        version_label="1.0.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode("form", "surface", "A founder asks", "site and email on tin.computer"),
                DiagramNode("triage", "step", "Read their site", "one model call, Gemini 4 Neon"),
                DiagramNode("no", "receipt", "A polite no", "a hackathon, event or large platform"),
                DiagramNode(
                    "evidence",
                    "step",
                    "Read five companies the same way",
                    "site, search pages, ad libraries, posts, news",
                ),
                DiagramNode(
                    "answers", "step", "Ask ChatGPT and Gemini", "eight buyer questions each"
                ),
                DiagramNode("score", "step", "Rate every channel", "one model call, side by side"),
                DiagramNode("page", "receipt", "The report page", "a private link on tin.computer"),
                DiagramNode("email", "receipt", "The email", "from Emre, with the link"),
            ),
            edges=(
                DiagramEdge("form", "triage"),
                DiagramEdge("triage", "no", label="not a fit"),
                DiagramEdge("triage", "evidence", label="a company"),
                DiagramEdge("triage", "answers", label="a company"),
                DiagramEdge("evidence", "score"),
                DiagramEdge("answers", "score"),
                DiagramEdge("score", "page"),
                DiagramEdge("page", "email"),
            ),
        ),
        schedule_modes=("on_demand",),
        agent_only=True,
        input_schema=growth_report.INPUT_SCHEMA,
        model_route=growth_report.ROUTE,
    ),
    BuiltinWorkflow(
        id=ai_visibility_run.WORKFLOW_ID,
        key=ai_visibility_run.KEY,
        title=ai_visibility_run.TITLE,
        description=ai_visibility_run.DESCRIPTION,
        executor=ai_visibility_run.KEY,
        version_label=ai_visibility_run.VERSION_LABEL,
        presentation=ai_visibility_run.PRESENTATION,
        schedule_modes=("on_demand", "weekly"),
        default_schedule=ai_visibility_run.DEFAULT_SCHEDULE,
        agent_only=True,
        input_schema=ai_visibility_run.INPUT_SCHEMA,
        model_route=ai_visibility_run.JUDGE_ROUTE,
    ),
    BuiltinWorkflow(
        id=crm_sync.WORKFLOW_ID,
        key=crm_sync.KEY,
        title="Bring your Attio lists into Leads",
        description=(
            "Read the Attio lists crm/universes.yaml maps and keep Leads in step with them: "
            "everyone selected is added or matched by LinkedIn profile or email and tagged with "
            "their universe, tier and signal. People who move universe or leave a list lose "
            "those tags; nobody is deleted. A list the file doesn't name is never read. When the "
            "file names a handover list, Tin also adds its open leads to that list, each with a "
            "note on why they fit and what they did, and marks them handed over; it changes "
            "nothing else in Attio. Counts go to crm/sync.md."
        ),
        executor=crm_sync.KEY,
        version_label="1.0.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode("map", "store", "crm/universes.yaml", "the lists and universes"),
                DiagramNode("attio", "store", "Attio", "the mapped lists, read only"),
                DiagramNode("select", "step", "Choose who goes where", "segment, tier, identifier"),
                DiagramNode("people", "step", "Keep Leads in step", "add, match, move, untag"),
                DiagramNode("handover", "step", "Hand leads over", "to the handover list in Attio"),
                DiagramNode("files", "receipt", "Counts, in Files", "crm/sync.md"),
            ),
            edges=(
                DiagramEdge("map", "select"),
                DiagramEdge("attio", "select"),
                DiagramEdge("select", "people"),
                DiagramEdge("people", "handover"),
                DiagramEdge("handover", "files"),
            ),
        ),
        schedule_modes=("on_demand", "daily"),
        default_schedule={"cadence": "daily", "local_time": "07:00"},
        system=OUTREACH_SYSTEM,
        input_schema=crm_sync.INPUT_SCHEMA,
        integration_requirements=(
            IntegrationRequirement(provider_key=ATTIO_PROVIDER, capabilities=("lists.read",)),
        ),
    ),
    BuiltinWorkflow(
        id=hubspot_handover.WORKFLOW_ID,
        key=hubspot_handover.KEY,
        title="Hand your leads over to HubSpot",
        description=(
            "Add each open lead to your HubSpot as a contact with an owner, a note on why they "
            "fit, what they did and what was written on LinkedIn, and a task with the next step. "
            "Someone already in HubSpot, by LinkedIn profile or email, gets the note and task on "
            "their contact, which is never changed; a contact who only shares the name is listed "
            "for you to check. crm/handover.yaml says who owns which leads. A run previews "
            "unless told to send; leads that went over are marked handed over in Tin. The list "
            "goes to crm/handover.md."
        ),
        executor=hubspot_handover.KEY,
        version_label="1.0.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode("rules", "store", "crm/handover.yaml", "who owns which leads"),
                DiagramNode("leads", "store", "Leads", "every open lead"),
                DiagramNode("match", "step", "Find each lead in HubSpot", "LinkedIn, email, name"),
                DiagramNode(
                    "add", "step", "Add to HubSpot", "contact, note and task, when sending"
                ),
                DiagramNode("mark", "step", "Mark handed over in Tin", "they leave their campaign"),
                DiagramNode("files", "receipt", "The list, in Files", "crm/handover.md"),
            ),
            edges=(
                DiagramEdge("rules", "match"),
                DiagramEdge("leads", "match"),
                DiagramEdge("match", "add"),
                DiagramEdge("add", "mark"),
                DiagramEdge("mark", "files"),
            ),
        ),
        schedule_modes=("on_demand", "daily"),
        default_schedule={"cadence": "daily", "local_time": "07:00"},
        system=OUTREACH_SYSTEM,
        input_schema=hubspot_handover.INPUT_SCHEMA,
        integration_requirements=(
            IntegrationRequirement(provider_key=HUBSPOT_PROVIDER, capabilities=("leads.write",)),
        ),
    ),
    BuiltinWorkflow(
        id=intel_world.WORKFLOW_ID,
        key=intel_world.KEY,
        title="Write today's world stories",
        description=(
            "Tin's shared world feed for daily intelligence: once a day, pull the last day's "
            "news from about 60 world sources (wires, Google News front pages, Techmeme, the "
            "Hacker News front page, Wikipedia's most viewed pages), have an agent write the "
            "day's stories with their sources, publish them to intel/world/<day>/STORIES.md and "
            "post a short summary to Tin's Slack. Every client's daily brief reads these "
            "stories. Runs only on Tin's own intelligence project."
        ),
        executor=intel_world.KEY,
        version_label="1.1.0",
        presentation=intel_world.PRESENTATION,
        schedule_modes=("on_demand", "daily"),
        agent_only=True,
        input_schema=intel_world.INPUT_SCHEMA,
    ),
    BuiltinWorkflow(
        id=intel_world.JUDGE_WORKFLOW_ID,
        key=intel_judge.WORLD_JUDGE_KEY,
        title="Judge today's world news",
        description=(
            "The agent inside Write today's world stories: searches and reads the day's items "
            "with the intel command, records each real event as a story with the items that "
            "cover it, sends the Slack brief as checked JSON and notes what was odd in the "
            "data. Started by Write today's world stories, never on its own."
        ),
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.1.0",
        presentation=intel_world.JUDGE_PRESENTATION,
        schedule_modes=("on_demand",),
        agent_only=True,
        input_schema=intel_judge.JUDGE_INPUT_SCHEMA,
        procedure=CodexProcedureSource(
            root=Path(__file__).resolve().parents[2] / "codex_procedures" / "intel.world_judge",
            entry_skill="world-stories",
            output_path_template=INTEL_SCOPES["world"][2],
            output_validator=INTEL_NOTES_VALIDATOR,
            output_max_bytes=INTEL_MAX_BYTES[INTEL_NOTES_VALIDATOR],
            # E2B refuses a sandbox over one hour; the judge takes 10 to 25 minutes.
            sandbox=SandboxProfile(profile=ISOLATED_SANDBOX_PROFILE, timeout_seconds=3600),
            agent=AgentSelection(ANTIGRAVITY, "gemini-4-neon", "high"),
            intel_scope="world",
        ),
    ),
    BuiltinWorkflow(
        id=intel_daily.WORKFLOW_ID,
        key=intel_daily.KEY,
        title=intel_daily.TITLE,
        description=intel_daily.DESCRIPTION,
        executor=intel_daily.KEY,
        version_label=intel_daily.VERSION_LABEL,
        presentation=intel_daily.PRESENTATION,
        schedule_modes=("on_demand", "daily"),
        default_schedule=dict(intel_daily.DEFAULT_SCHEDULE),
        agent_only=True,
        input_schema=intel_daily.INPUT_SCHEMA,
        # No integration of the client's own: its X List is read through the intel host
        # project's X connection, and its brief posts through the host's Slack.
    ),
    BuiltinWorkflow(
        id=intel_daily.JUDGE_WORKFLOW_ID,
        key=intel_judge.CLIENT_JUDGE_KEY,
        title=intel_daily.JUDGE_TITLE,
        description=intel_daily.JUDGE_DESCRIPTION,
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.3.0",
        presentation=intel_daily.JUDGE_PRESENTATION,
        schedule_modes=("on_demand",),
        agent_only=True,
        input_schema=intel_judge.JUDGE_INPUT_SCHEMA,
        procedure=CodexProcedureSource(
            root=Path(__file__).resolve().parents[2] / "codex_procedures" / "intel.client_judge",
            entry_skill="client-intel",
            output_path_template=INTEL_SCOPES["client"][2],
            output_validator=INTEL_REPORT_VALIDATOR,
            output_max_bytes=INTEL_MAX_BYTES[INTEL_REPORT_VALIDATOR],
            # E2B refuses a sandbox over one hour; the judge takes 10 to 25 minutes.
            sandbox=SandboxProfile(profile=ISOLATED_SANDBOX_PROFILE, timeout_seconds=3600),
            agent=AgentSelection(ANTIGRAVITY, "gemini-4-neon", "high"),
            intel_scope="client",
        ),
    ),
    BuiltinWorkflow(
        id=weekly_update.WORKFLOW_ID,
        key=weekly_update.KEY,
        title=weekly_update.TITLE,
        description=weekly_update.DESCRIPTION,
        executor=weekly_update.KEY,
        version_label=weekly_update.VERSION_LABEL,
        presentation=weekly_update.PRESENTATION,
        schedule_modes=("on_demand", "weekly"),
        default_schedule=dict(weekly_update.DEFAULT_SCHEDULE),
        agent_only=True,
        input_schema=weekly_update.INPUT_SCHEMA,
        review_policy=WEEKLY_UPDATE_REVIEW_POLICY,
        # Code reads each connection the project has; none is needed, and the update says
        # what it couldn't read. Slack is the project's own connection, through the saved
        # workflow's summary channels.
    ),
    BuiltinWorkflow(
        id=weekly_update.WRITER_WORKFLOW_ID,
        key=weekly_update.WRITER_KEY,
        title=weekly_update.WRITER_TITLE,
        description=weekly_update.WRITER_DESCRIPTION,
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label=weekly_update.WRITER_VERSION_LABEL,
        presentation=weekly_update.WRITER_PRESENTATION,
        schedule_modes=("on_demand",),
        agent_only=True,
        input_schema=weekly_update.WRITER_INPUT_SCHEMA,
        # Optional: the writer reads more through what the project connected, nothing else.
        integration_requirements=(
            IntegrationRequirement(GSC_PROVIDER, ("search_analytics.read",), required=False),
            IntegrationRequirement(
                POSTHOG_PROVIDER, ("query.read", "definitions.read"), required=False
            ),
            IntegrationRequirement(AGENT_TRAFFIC_PROVIDER, ("reports.read",), required=False),
        ),
        procedure=CodexProcedureSource(
            root=Path(__file__).resolve().parents[2]
            / "codex_procedures"
            / "client.weekly_update_writer",
            entry_skill="weekly-update",
            output_path_template=weekly_update.WRITER_OUTPUT_TEMPLATE,
            output_max_bytes=weekly_update.WRITER_MAX_BYTES,
            # E2B refuses a sandbox over one hour.
            sandbox=SandboxProfile(profile=ISOLATED_SANDBOX_PROFILE, timeout_seconds=3600),
            agent=AgentSelection(ANTIGRAVITY, "gemini-4-neon", "high"),
            services={
                # 32 calls in all, Tin's runaway guard for a procedure's services.
                "gsc": {
                    "provider_key": GSC_PROVIDER,
                    "max_calls": 14,
                    "max_response_bytes": 200_000,
                },
                "posthog": {
                    "provider_key": POSTHOG_PROVIDER,
                    "max_calls": 12,
                    "max_response_bytes": 200_000,
                },
                "site": {
                    "provider_key": AGENT_TRAFFIC_PROVIDER,
                    "max_calls": 6,
                    "max_response_bytes": 200_000,
                },
            },
        ),
    ),
    BuiltinWorkflow(
        id=intel_sources_seed.WORKFLOW_ID,
        key=intel_sources_seed.KEY,
        title=intel_sources_seed.TITLE,
        description=intel_sources_seed.DESCRIPTION,
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label=intel_sources_seed.VERSION_LABEL,
        presentation=intel_sources_seed.PRESENTATION,
        schedule_modes=("on_demand",),
        agent_only=True,
        input_schema=intel_sources_seed.INPUT_SCHEMA,
        prerequisites=(
            WorkflowPrerequisite(
                kind="artifact",
                level="required",
                path="company.md",
                reason="The sources are chosen for the client company.md describes; write it "
                "at the root of the project files first.",
            ),
        ),
        procedure=CodexProcedureSource(
            root=Path(__file__).resolve().parents[2] / "codex_procedures" / intel_sources_seed.KEY,
            entry_skill=intel_sources_seed.ENTRY_SKILL,
            output_path_template=intel_sources_seed.OUTPUT_TEMPLATE,
            output_max_bytes=intel_sources_seed.OUTPUT_MAX_BYTES,
            # The two configs and the X accounts, beside the summary that links them.
            output_assets=AssetPolicy(
                max_files=len(intel_sources_seed.ASSET_FILES),
                max_bytes=intel_sources_seed.ASSETS_MAX_BYTES,
                kinds=("json",),
            ),
            # E2B refuses a sandbox over one hour.
            sandbox=SandboxProfile(profile=ISOLATED_SANDBOX_PROFILE, timeout_seconds=3600),
            agent=AgentSelection(ANTIGRAVITY, "gemini-4-neon", "high"),
            # Live source checks from Tin's own servers, X search through Tin's X session and
            # the client's Slack channel, on one grant (intel_sources_tools).
            intel_probes=intel_sources_seed.MAX_PROBES,
            x_searches=intel_sources_seed.MAX_X_SEARCHES,
        ),
    ),
    BuiltinWorkflow(
        id=ai_visibility_panel.WORKFLOW_ID,
        key=ai_visibility_panel.KEY,
        title=ai_visibility_panel.TITLE,
        description=ai_visibility_panel.DESCRIPTION,
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label=ai_visibility_panel.VERSION_LABEL,
        presentation=ai_visibility_panel.PRESENTATION,
        schedule_modes=("on_demand",),
        agent_only=True,
        input_schema=ai_visibility_panel.INPUT_SCHEMA,
        prerequisites=(
            WorkflowPrerequisite(
                kind="artifact",
                level="required",
                path="company.md",
                reason="The panel is written for the client company.md describes; write it at "
                "the root of the project files first.",
            ),
        ),
        procedure=CodexProcedureSource(
            root=Path(__file__).resolve().parents[2] / "codex_procedures" / ai_visibility_panel.KEY,
            entry_skill=ai_visibility_panel.ENTRY_SKILL,
            output_path_template=ai_visibility_panel.OUTPUT_TEMPLATE,
            output_max_bytes=ai_visibility_panel.OUTPUT_MAX_BYTES,
            # The panel itself, beside the account of it that links it.
            output_assets=AssetPolicy(
                max_files=len(ai_visibility_panel.ASSET_FILES),
                max_bytes=ai_visibility_panel.ASSETS_MAX_BYTES,
                kinds=("json",),
            ),
            # E2B refuses a sandbox over one hour.
            sandbox=SandboxProfile(profile=ISOLATED_SANDBOX_PROFILE, timeout_seconds=3600),
            agent=AgentSelection(ANTIGRAVITY, "gemini-4-neon", "high"),
        ),
    ),
    BuiltinWorkflow(
        id=rb2b.WORKFLOW_ID,
        key=rb2b.KEY,
        title="Read a visitor RB2B identified",
        description=(
            "When RB2B names a visitor to your site, keep them in Leads, read their visit in "
            "your PostHog (pages, time, how they arrived, earlier visits and a replay), rate "
            "their fit against strategy/ICP.md with a web search, look for a warm "
            "path through your team's LinkedIn connections, post a good or "
            "strong fit to the project's Slack channel when one is set (the rest go in an "
            "evening digest), and list the latest visitors in people/rb2b-visitors.md. When "
            "RB2B names only a company, check whether its site still opens and judge with a web "
            "search whether it's worth chasing, and who owns it now if it was bought; if it is, "
            "find people there through Delegate (at the owner when it was bought), read their "
            "LinkedIn profiles, drop the same person listed twice and abandoned profiles, keep "
            "up to three and rate them together in Leads, and post a good or strong company "
            "with them. Tin starts "
            "it for each visit RB2B posts to your project's webhook, set up under Integrations."
        ),
        executor=rb2b.KEY,
        version_label="1.7.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "hook",
                    "surface",
                    "RB2B posts a visitor",
                    "to your project's own webhook address",
                ),
                DiagramNode("people", "store", "Leads", "name, headline, company, location"),
                DiagramNode(
                    "judge",
                    "step",
                    "Judge the company",
                    "its site, who owns it, worth chasing?",
                ),
                DiagramNode(
                    "find",
                    "surface",
                    "Find people to contact",
                    "finder, profile reads, then a review",
                ),
                DiagramNode(
                    "visit",
                    "surface",
                    "Read the visit in PostHog",
                    "ten minutes on: pages, time, how they came",
                ),
                DiagramNode(
                    "rate",
                    "step",
                    "Rate their fit",
                    "against your ICP, with a web search",
                ),
                DiagramNode(
                    "slack",
                    "surface",
                    "Post good fits in Slack",
                    "with a person's warm path, the rest at 18:00",
                ),
                DiagramNode(
                    "files",
                    "receipt",
                    "The latest visitors, in Files",
                    "people/rb2b-visitors.md",
                ),
            ),
            edges=(
                DiagramEdge("hook", "people", "signal", label="a person"),
                DiagramEdge("hook", "judge", "signal", label="company only"),
                DiagramEdge("people", "visit"),
                DiagramEdge("visit", "rate"),
                DiagramEdge("judge", "find", label="worth chasing"),
                DiagramEdge("find", "rate", label="up to three, rated together"),
                DiagramEdge("judge", "slack", label="not worth chasing: the digest"),
                DiagramEdge("rate", "slack"),
                DiagramEdge("slack", "files"),
                DiagramEdge("people", "files", label="forgotten"),
            ),
        ),
        schedule_modes=("on_demand",),
        system=PRODUCT_QA_SYSTEM,
        agent_only=True,
        input_schema=rb2b.INPUT_SCHEMA,
        model_route=people_icp.ROUTE,
    ),
    BuiltinWorkflow(
        id=linkedin_requests.WORKFLOW_ID,
        key=linkedin_requests.KEY,
        title="Send your connection requests",
        description=(
            "Send LinkedIn connection requests to the people in your campaigns and anyone you "
            "choose, one at a time from your saved session: every day in your hours, at least 15 "
            "minutes apart, under a daily and weekly cap, each only after a fresh check that you "
            "aren't connected or already invited. It finishes once the last one is sent; your "
            "LinkedIn reads and campaign runs then see who accepted, about once a day for three "
            "weeks, and withdraw the requests nobody answered by then. Tin starts it when a "
            "campaign, a visitor alert or your choice queues people."
        ),
        executor=linkedin_requests.KEY,
        version_label="1.5.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "queued", "store", "People to ask", "from a campaign, an alert, or you"
                ),
                DiagramNode(
                    "wait",
                    "wait",
                    "Wait for the next turn",
                    "every day, in your hours, 15+ min apart",
                ),
                DiagramNode(
                    "check",
                    "step",
                    "Check before sending",
                    "skip anyone connected or already invited",
                ),
                DiagramNode(
                    "send", "surface", "Send one request", "from your session, with its note"
                ),
                DiagramNode("people", "store", "Leads", "invited, then accepted"),
                DiagramNode(
                    "files",
                    "receipt",
                    "What happened, in Files",
                    "people/connection-requests.md",
                ),
            ),
            edges=(
                DiagramEdge("queued", "wait", "signal", "queued"),
                DiagramEdge("wait", "check"),
                DiagramEdge("check", "send"),
                DiagramEdge("send", "people"),
                DiagramEdge("people", "wait", label="next request"),
                DiagramEdge("people", "files"),
            ),
        ),
        schedule_modes=("on_demand",),
        system=LINKEDIN_SYSTEM,
        agent_only=True,
        input_schema=linkedin_requests.INPUT_SCHEMA,
        integration_requirements=(
            IntegrationRequirement(
                provider_key=connection_collection.PROVIDER,
                capabilities=(connection_collection.CAPABILITY,),
            ),
        ),
    ),
    BuiltinWorkflow(
        id=linkedin_messages_store.WORKFLOW_ID,
        key=linkedin_messages_store.KEY,
        title="Send a LinkedIn message to people you name",
        description=(
            "Send one message from your LinkedIn to each of your connections you name by "
            "profile link, with {first_name} filled in as LinkedIn shows it, one at a time "
            "from your saved session: weekdays in your sending hours, a few minutes apart, up "
            "to 20 a day, each only after a fresh check that you're connected. Anyone who "
            "isn't a connection is skipped, and nobody gets the same words from you twice. "
            "What happened to each person is in people/linkedin-messages/ in Files. Runs on "
            "your LinkedIn, or on a teammate's you pick as the account."
        ),
        executor=linkedin_messages_store.KEY,
        version_label="1.0.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode("named", "store", "People you name", "profile links, and one message"),
                DiagramNode(
                    "wait",
                    "wait",
                    "Wait for the next turn",
                    "weekdays, in your hours, a few minutes apart",
                ),
                DiagramNode(
                    "check",
                    "step",
                    "Check before sending",
                    "skip anyone who isn't a connection",
                ),
                DiagramNode(
                    "send", "surface", "Send one message", "from your session, first name filled"
                ),
                DiagramNode(
                    "files",
                    "receipt",
                    "What happened, in Files",
                    "people/linkedin-messages/",
                ),
            ),
            edges=(
                DiagramEdge("named", "wait"),
                DiagramEdge("wait", "check"),
                DiagramEdge("check", "send", label="connected"),
                DiagramEdge("send", "wait", label="next person"),
                DiagramEdge("send", "files", label="nobody left"),
            ),
        ),
        schedule_modes=("on_demand",),
        system=LINKEDIN_SYSTEM,
        # Sends from a member's LinkedIn: started by an agent over MCP, not from the catalog.
        agent_only=True,
        input_schema=linkedin_messages_store.INPUT_SCHEMA,
        integration_requirements=(
            IntegrationRequirement(
                provider_key=connection_collection.PROVIDER,
                capabilities=(connection_collection.CAPABILITY,),
            ),
        ),
    ),
    BuiltinWorkflow(
        id=linkedin_campaign.WORKFLOW_ID,
        key=linkedin_campaign.KEY,
        title="Run your LinkedIn campaigns",
        description=(
            "Once a day, run every active campaign in Campaigns whose sender is one LinkedIn "
            "account: put open leads into the campaign that fits them or leave them out, queue "
            "the connection requests due, read who accepted and who replied, withdraw "
            "requests nobody answered in three weeks, hand over or close "
            "the leads who replied, and send the messages and follow-ups due, each written from "
            "the step's saved words. Requests go out in your connection requests run and "
            "messages under your account's message pacing; the day's numbers are in "
            "people/linkedin-campaigns/ in Files. Runs on your LinkedIn, or on a teammate's you "
            "pick as the account. One saved run per account covers all of its campaigns."
        ),
        executor=linkedin_campaign.KEY,
        version_label="2.1.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode("leads", "store", "Open leads in no campaign", "best fit first"),
                DiagramNode(
                    "enroll", "step", "Place each lead", "one campaign or none, with a reason"
                ),
                DiagramNode(
                    "requests",
                    "step",
                    "Queue connection requests",
                    "each with its note, sent by your requests run",
                ),
                DiagramNode(
                    "read",
                    "surface",
                    "Read who accepted and replied",
                    "and withdraw requests unanswered for 3 weeks",
                ),
                DiagramNode(
                    "replies",
                    "step",
                    "Read each reply",
                    "handed over, or closed with a reason",
                ),
                DiagramNode(
                    "write",
                    "step",
                    "Write the messages due",
                    "saved words, fitted to the person",
                ),
                DiagramNode(
                    "messages",
                    "surface",
                    "Send them",
                    "one at a time, under your caps",
                ),
                DiagramNode(
                    "files",
                    "receipt",
                    "The day's numbers in Files",
                    "who joined, who replied, what went",
                ),
            ),
            edges=(
                DiagramEdge("leads", "enroll"),
                DiagramEdge("enroll", "requests"),
                DiagramEdge("requests", "read"),
                DiagramEdge("read", "replies"),
                DiagramEdge("replies", "write"),
                DiagramEdge("write", "messages"),
                DiagramEdge("messages", "files"),
            ),
        ),
        schedule_modes=("on_demand", "daily"),
        default_schedule={"cadence": "daily", "local_time": "08:00"},
        system=LINKEDIN_SYSTEM,
        input_schema=campaign_run.INPUT_SCHEMA,
        model_route=campaign_run.ROUTE,
        integration_requirements=(
            IntegrationRequirement(
                provider_key=connection_collection.PROVIDER,
                capabilities=(connection_collection.CAPABILITY,),
            ),
        ),
    ),
    BuiltinWorkflow(
        id=UUID("00000000-0000-4000-8000-000000000025"),
        key=content_plan.KEY,
        public_mcp=PublicMCPExposure("start_content_plan", destructive=True, open_world=True),
        title="Plan upcoming content",
        description=(
            "Turn your audit, keyword research, competitors and product into an editable two-week "
            "to six-month roadmap that ships every week: alternatives and comparison pages for "
            "your real competitors, answer pages for the questions buyers ask search and AI "
            "assistants, pages for each workflow, integration or use case your product has, "
            "guides, and refreshes of existing pages, each new page with the address it will have. "
            "A planning agent researches and proposes; Tin checks each piece against your site "
            "and fills every week. The plan opens with "
            "which page serves each keyword group, page and competitor, and you approve it in "
            "Decisions before anything is drafted. Does not write or publish anything."
        ),
        executor=content_plan.KEY,
        version_label="1.3.0",
        review_policy=CONTENT_PLAN_REVIEW_POLICY,
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "program",
                    "step",
                    "Check the content program",
                    "saved program, exact audit and keyword plan",
                ),
                DiagramNode(
                    "research",
                    "step",
                    "Gather the research",
                    "audit, keywords, page decisions, traffic",
                ),
                DiagramNode(
                    "batch", "step", "Prepare the next batch", "next due batch, no model call"
                ),
                DiagramNode(
                    "pages",
                    "step",
                    "Read existing pages",
                    "60 in full, the outline of every other",
                ),
                DiagramNode(
                    "model",
                    "step",
                    "Research competitors and plan",
                    "a planning agent checks rivals, then plans",
                ),
                DiagramNode(
                    "allocate",
                    "step",
                    "Fill every week",
                    "checks each piece, names its nearest pages",
                ),
                DiagramNode(
                    "files",
                    "store",
                    "Plan in project Files",
                    "PLAN.md, plan.json, evidence, competitors",
                ),
                DiagramNode(
                    "approve",
                    "gate",
                    "Approve the plan",
                    "targets and pages first, no timer",
                ),
            ),
            edges=(
                DiagramEdge("program", "research", "call", "first run or a revision"),
                DiagramEdge("program", "batch", "call", "later runs"),
                DiagramEdge("research", "pages"),
                DiagramEdge("pages", "model"),
                DiagramEdge("model", "allocate"),
                DiagramEdge("allocate", "files"),
                DiagramEdge("batch", "files"),
                DiagramEdge("files", "approve", "call", "first plan only"),
            ),
        ),
        prerequisites=(
            WorkflowPrerequisite(
                kind="run",
                level="required",
                workflow=AUDIT_KEY,
                via_input="audit_run_id",
                reason="Content planning consumes one exact successful organic audit publication.",
            ),
            WorkflowPrerequisite(
                kind="run",
                level="required",
                workflow=KEYWORD_KEY,
                via_input="keyword_run_id",
                reason="Content planning consumes one exact successful keyword plan publication.",
            ),
        ),
        system=ORGANIC_TRAFFIC_SYSTEM,
        schedule_modes=("on_demand", "weekly"),
        input_schema=content_plan.INPUT_SCHEMA,
        model_route=ModelRoute(
            key=content_plan_editorial.ROUTE_KEY,
            provider=ProviderName.OPENAI,
            model=content_plan_editorial.POLICY["model"],
            capabilities=frozenset({ModelCapability.TEXT, ModelCapability.JSON_SCHEMA}),
        ),
    ),
    BuiltinWorkflow(
        id=BLOG_POST_WORKFLOW_ID,
        key=BLOG_POST_KEY,
        title="Write today's blog post",
        description="Every day, write one blog post from the news: an agent reads the day's "
        "stories from Read your market every morning and the world feed, company.md, blog.md "
        "(your blog's own rules), your writing style and your earlier posts, picks the one "
        "subject your readers most need this week, researches it on the web, Hacker News "
        "and X with subagents, plans the story, writes the post in your website repository "
        "the way your posts are built, draws its header and looks at the finished page at "
        "phone and desktop width. When the subject suits a LinkedIn feed it also drafts a "
        "LinkedIn post with its image. A fresh editor then rewrites the words, a script "
        "checks lengths, calls to action and machine-written wording, and the agent finds "
        "three places to share the post. Tin opens a pull request with the post, tells your "
        "team with a short summary and the LinkedIn draft (nothing is posted to LinkedIn), "
        "and keeps the agent's notes in Files. Choose to merge without a review and Tin "
        "merges it once your site's build passes, then asks Google to index the post when "
        "Search Console is open to the project. Needs company.md and a connected website "
        "repository; blog.md is optional.",
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.7.0",
        schedule_modes=("on_demand", "daily"),
        # A missed day's post is gone; one more attempt costs less than the gap.
        retry_failed_scheduled_runs=True,
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "news", "store", "Today's news", "your market's stories and the world feed"
                ),
                DiagramNode(
                    "rules", "store", "Your rules", "company.md, blog.md, writing style, posts"
                ),
                DiagramNode(
                    "research",
                    "surface",
                    "Pick and research one subject",
                    "subagents on primary sources, options, reaction",
                ),
                DiagramNode(
                    "write",
                    "step",
                    "Outline and write the post",
                    "paragraph by paragraph, then in your site's code",
                ),
                DiagramNode(
                    "linkedin",
                    "step",
                    "Draft for LinkedIn",
                    "a post and image, when the subject suits a feed",
                ),
                DiagramNode(
                    "edit",
                    "surface",
                    "Edit and check",
                    "a fresh editor, then a script on the wording",
                ),
                DiagramNode(
                    "pull_request",
                    "surface",
                    "Pull request and Slack note",
                    "merged if you chose, then sent to Google",
                ),
                DiagramNode("receipt", "receipt", "Notes in Files", "reports/blog, PR linked"),
            ),
            edges=(
                DiagramEdge("news", "research"),
                DiagramEdge("rules", "research"),
                DiagramEdge("research", "write"),
                DiagramEdge("write", "linkedin"),
                DiagramEdge("linkedin", "edit"),
                DiagramEdge("edit", "pull_request"),
                DiagramEdge("pull_request", "receipt"),
            ),
        ),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "direction": {
                    "type": "string",
                    "default": "",
                    "maxLength": 2000,
                    "title": "Anything for today",
                    "description": "Optional. A subject to prefer or avoid today, or a note "
                    "for the writer. The blog's standing rules belong in blog.md.",
                    "x-tin-ui": {"control": "textarea", "order": 10},
                },
                "delivery": {
                    "type": "string",
                    "enum": ["pull_request", "main"],
                    "default": "pull_request",
                    "title": "Where the post goes",
                    "description": "pull_request leaves each post as a pull request for you "
                    "to merge. main merges it without a review once your site's build "
                    "passes; a post Tin can't merge stays a pull request.",
                    "x-tin-ui": {"control": "select", "order": 20},
                },
            },
            "required": ["project_id"],
        },
        integration_requirements=(
            IntegrationRequirement(
                provider_key=GITHUB_PROVIDER,
                capabilities=(
                    "contents.read",
                    "contents.write",
                    "pull_requests.read",
                    "pull_requests.write",
                ),
                required=True,
            ),
        ),
        procedure=CodexProcedureSource(
            root=Path(__file__).resolve().parents[2] / "codex_procedures" / BLOG_POST_KEY,
            entry_skill="blog-post",
            github_pull_request=GitHubPullRequestProcedure(
                receipt_path_template="reports/blog/{run_id}.md",
                # The agent runs the site's own checks and fixes what they report; nothing
                # here fails a run that already wrote its post.
                verification_commands=(),
                # Runaway guards: a post is a page, a header and an index entry.
                max_files=MAX_PROCEDURE_PULL_REQUEST_FILES,
                max_bytes=MAX_PROCEDURE_PULL_REQUEST_BYTES,
            ),
            # E2B refuses a sandbox over one hour.
            sandbox=SandboxProfile(profile=ISOLATED_SANDBOX_PROFILE, timeout_seconds=3600),
            agent=AgentSelection(ANTIGRAVITY, "gemini-4-neon", "high"),
            # Public X search on Tin's own X connection, for clients that never connected X.
            x_searches=120,
        ),
    ),
    BuiltinWorkflow(
        id=CONTENT_PLAN_RESEARCH_WORKFLOW_ID,
        key=content_plan_agent.RESEARCH_KEY,
        title="Research the content plan",
        description="The planning agent inside Plan upcoming content: reads the brief Tin "
        "prepared, the audit, keyword research, Code map and brand files, settles the "
        "competitive set by searching four channels in parallel and checking every candidate "
        "on its own site, searches where a choice depends on what ranks, and proposes a "
        "prioritized portfolio of pages for every week. Started by Plan upcoming content, "
        "never on its own.",
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.3.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "brief", "store", "Tin's planning brief", "program, competitor leads, pages"
                ),
                DiagramNode(
                    "read",
                    "step",
                    "Read the project",
                    "audit, keywords, Code map, brand, Page decisions",
                ),
                DiagramNode(
                    "channels",
                    "surface",
                    "Four competitor searches",
                    "roundups, job and stack, launches, compare pages",
                ),
                DiagramNode(
                    "check",
                    "step",
                    "Check each competitor",
                    "its own site: direct, adjacent, diy or drift",
                ),
                DiagramNode("web", "surface", "Search results", "what ranks for each page"),
                DiagramNode(
                    "choose",
                    "step",
                    "Choose and order pages",
                    "competitors, families, answers, refreshes",
                ),
                DiagramNode(
                    "portfolio",
                    "store",
                    "Portfolio in project Files",
                    "PORTFOLIO.md, checked before it ends",
                ),
                DiagramNode(
                    "receipt", "receipt", "Back to the content plan", "Tin fills every week"
                ),
            ),
            edges=(
                DiagramEdge("brief", "read"),
                DiagramEdge("read", "channels", "call", "subagents in parallel"),
                DiagramEdge("channels", "check"),
                DiagramEdge("check", "web"),
                DiagramEdge("web", "choose"),
                DiagramEdge("read", "choose"),
                DiagramEdge("choose", "portfolio"),
                DiagramEdge("portfolio", "receipt"),
            ),
        ),
        system=ORGANIC_TRAFFIC_SYSTEM,
        schedule_modes=("on_demand",),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "plan_run_id": {"type": "string", "format": "uuid"},
                "brief_folder": {"type": "string", "maxLength": 200},
                "brief_revision": {"type": "string", "pattern": "^[0-9a-f]{40}$"},
                "host": {"type": "string", "maxLength": 253},
                "slots": {"type": "integer", "minimum": 1, "maximum": 81},
            },
            "required": [
                "project_id",
                "plan_run_id",
                "brief_folder",
                "brief_revision",
                "host",
                "slots",
            ],
        },
        procedure=CodexProcedureSource(
            root=Path(__file__).resolve().parents[2]
            / "codex_procedures"
            / content_plan_agent.RESEARCH_KEY,
            entry_skill="content-portfolio",
            output_path_template=content_plan_agent.PATH_TEMPLATE,
            output_validator=content_plan_agent.VALIDATOR,
            output_max_bytes=content_plan_agent.MAX_PORTFOLIO_BYTES,
            sandbox=SandboxProfile(timeout_seconds=3600),
        ),
    ),
    BuiltinWorkflow(
        id=UUID("00000000-0000-4000-8000-000000000024"),
        key=KEYWORD_KEY,
        public_mcp=PublicMCPExposure("start_keyword_plan", destructive=True, open_world=True),
        title="Plan keyword opportunities",
        description=(
            "Research buyer searches, competitor keywords, and a bounded sample of Google results. "
            "Get an evidence-backed keyword inventory for content planning. "
            "No audit or GitHub required; does not create a calendar, write articles, or publish."
        ),
        executor=KEYWORD_KEY,
        # 0.7.1 added monthly/quarterly schedules; 0.8.0 pins keyword-plan-v8, 0.9.0 v9.
        version_label="0.9.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "seeds",
                    "step",
                    "Propose seed phrases",
                    "up to 8 by one model call, or your own",
                ),
                DiagramNode(
                    "search_console",
                    "surface",
                    "Search Console queries",
                    "90 days, only when the property matches",
                ),
                DiagramNode(
                    "lookups",
                    "surface",
                    "DataForSEO keyword data",
                    "your site, up to 3 rivals, platforms dropped",
                ),
                DiagramNode(
                    "screen",
                    "step",
                    "Screen for your buyers",
                    "up to 600 in calls of 50, best 300 kept",
                ),
                DiagramNode(
                    "samples",
                    "surface",
                    "Sample Google results",
                    "up to 40 live result pages, best fit first",
                ),
                DiagramNode(
                    "group",
                    "step",
                    "Group by buyer intent",
                    "up to 80, high only with measured demand",
                ),
                DiagramNode(
                    "files",
                    "store",
                    "Keyword plan in project Files",
                    "PLAN.md, keywords.json, evidence.json",
                ),
            ),
            edges=(
                DiagramEdge("seeds", "lookups"),
                DiagramEdge("lookups", "screen"),
                DiagramEdge("search_console", "screen"),
                DiagramEdge("screen", "samples"),
                DiagramEdge("samples", "group"),
                DiagramEdge("group", "files"),
            ),
        ),
        system=ORGANIC_TRAFFIC_SYSTEM,
        schedule_modes=("on_demand", "monthly"),
        model_route=ModelRoute(
            key=KEYWORD_ROUTE_KEY,
            provider=ProviderName.OPENAI,
            model=KEYWORD_POLICY["model"],
            capabilities=frozenset({ModelCapability.TEXT, ModelCapability.JSON_SCHEMA}),
        ),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "site_url": {
                    "type": "string",
                    "format": "uri",
                    "pattern": "^https://",
                    "minLength": 10,
                    "maxLength": 500,
                    "title": "Public website",
                    "description": "Exact HTTPS origin without a path or query.",
                    "x-tin-ui": {"control": "text", "order": 10},
                },
                "market": {
                    "type": "string",
                    "enum": list(MARKETS),
                    "title": "Buyer market",
                    "description": "Country for English keyword research.",
                    "x-tin-ui": {"control": "select", "order": 20},
                },
                "buyer_context": {
                    "type": "string",
                    "minLength": 20,
                    "maxLength": 2000,
                    "title": "Product and buyers",
                    "description": (
                        "What the product does, who needs it, and the problems they search for."
                    ),
                    "x-tin-ui": {"control": "textarea", "order": 30},
                },
                "seed_phrases": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1, "maxLength": 120},
                    "maxItems": 8,
                    "default": [],
                    "title": "Optional seed phrases",
                    "description": (
                        "Up to eight phrases. Leave empty to derive seeds from buyer context."
                    ),
                },
                "competitor_hosts": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 4, "maxLength": 253},
                    "maxItems": 3,
                    "default": [],
                    "title": "Optional competitor hosts",
                    "description": (
                        "Up to three public domains. Leave empty to discover search competitors."
                    ),
                },
                "audit_run_id": {
                    "type": "string",
                    "maxLength": 36,
                    "default": "",
                    "title": "Optional audit run ID",
                    "description": (
                        "A successful audit for this exact site and market in this project."
                    ),
                    "x-tin-ui": {"control": "text", "order": 60},
                },
                "use_search_console": {
                    "type": "boolean",
                    "default": True,
                    "title": "Use matching Search Console data",
                    "description": (
                        "Optional enrichment from this project's connected property, "
                        "if it matches the website."
                    ),
                    "x-tin-ui": {"control": "segmented", "order": 70},
                },
                "max_cost_usd": {
                    "type": "number",
                    "minimum": 2,
                    "maximum": 25,
                    "default": 2,
                    "title": "Maximum research spend (USD)",
                    "description": (
                        "Includes conservative provider and model reservations. "
                        "Also bounded by the server's enabled ceiling."
                    ),
                    "x-tin-ui": {"control": "number", "order": 80},
                },
            },
            "required": ["project_id", "site_url", "market", "buyer_context"],
        },
    ),
    BuiltinWorkflow(
        id=ORGANIC_AUDIT_WORKFLOW_ID,
        key=AUDIT_KEY,
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "reads",
                    "step",
                    "Read the site and Search Console",
                    "robots, sitemaps, picks up to 100 pages",
                ),
                DiagramNode(
                    "crawl",
                    "surface",
                    "DataForSEO crawl",
                    "OnPage API, sitemap or links, JavaScript off",
                ),
                DiagramNode(
                    "pages", "step", "Read the chosen pages", "static HTML, four at a time"
                ),
                DiagramNode("poll", "wait", "Every 30 seconds", "until done, at most an hour"),
                DiagramNode(
                    "questions",
                    "step",
                    "Ask the buyer questions",
                    "up to 8, 3 answers with search, 1 without",
                ),
                DiagramNode(
                    "engines",
                    "surface",
                    "Six AI engines",
                    "ChatGPT, Gemini, Google, Claude, Perplexity",
                ),
                DiagramNode(
                    "files",
                    "store",
                    "Audit in project Files",
                    "AUDIT.md, findings, evidence, LATEST.json",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Publish receipt",
                    "one commit, only LATEST.json is replaced",
                ),
            ),
            edges=(
                DiagramEdge("reads", "crawl"),
                DiagramEdge("reads", "pages"),
                DiagramEdge("crawl", "poll"),
                DiagramEdge("pages", "poll"),
                DiagramEdge("poll", "questions", "signal"),
                DiagramEdge("questions", "engines"),
                DiagramEdge("engines", "files"),
                DiagramEdge("files", "receipt"),
            ),
        ),
        public_mcp=PublicMCPExposure("start_organic_audit", destructive=True, open_world=True),
        title="Audit organic visibility",
        description=(
            "Audit technical SEO and AI visibility (GEO). Read robots.txt, sitemaps and "
            "Search Console queries, check up to 100 public pages by default, chosen by "
            "search impressions and URL section, and see whether AI answers mention, cite, "
            "or recommend your business, in the ChatGPT and Gemini apps, Google AI Mode and "
            "AI Overviews, and the Claude and Perplexity API models. Get prioritized findings "
            "with evidence and fixes. No GitHub required."
        ),
        executor=AUDIT_KEY,
        # 0.9.1: the same organic-audit-v13 run, now also on a monthly or quarterly schedule.
        # 0.10.0: organic-audit-v14 follows links when the site has no sitemap.
        # 0.11.0: organic-audit-v15 drafts up to sixteen questions from public pages and
        # Search Console searches, and no longer reads organic.prompt_panel.
        # 0.12.0: organic-audit-v16 adds the other address (www or bare), missing structured
        # data, complete link previews and links to a privacy policy and terms.
        # 0.13.0: organic-audit-v17 reports indexable pages that have no canonical tag.
        version_label="0.13.0",
        model_route=ModelRoute(
            key="organic.audit.visibility.v1",
            provider=ProviderName.OPENAI,
            model=AUDIT_POLICY["model"],
            capabilities=frozenset({ModelCapability.TEXT, ModelCapability.JSON_SCHEMA}),
        ),
        system=ORGANIC_TRAFFIC_SYSTEM,
        schedule_modes=("on_demand", "monthly"),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "site_url": {
                    "type": "string",
                    "format": "uri",
                    "pattern": "^https://",
                    "minLength": 10,
                    "maxLength": 500,
                    "title": "Public website",
                    "description": (
                        "English marketing site. Use its exact HTTPS origin, "
                        "without a path or query."
                    ),
                    "x-tin-ui": {"control": "text", "order": 10},
                },
                "market": {
                    "type": "string",
                    "enum": list(MARKETS),
                    "title": "Buyer market",
                    "description": (
                        "Country for the English-language buyer questions; "
                        "not inferred from timezone."
                    ),
                    "x-tin-ui": {"control": "select", "order": 20},
                },
                "refresh_questions": {
                    "type": "boolean",
                    "default": False,
                    "title": "Draft new buyer questions",
                    "description": (
                        "Later audits of the same site and market reuse the last question set "
                        "so AI results compare. Turn on to draft a new set; comparison starts "
                        "again."
                    ),
                    "x-tin-ui": {"control": "segmented", "order": 30},
                },
            },
            "required": ["project_id", "site_url", "market"],
        },
    ),
    BuiltinWorkflow(
        id=DESIGN_MD_WORKFLOW_ID,
        key=WORKFLOW_NAME,
        public_mcp=PublicMCPExposure("start_project_design", destructive=True, open_world=False),
        title="Generate project design",
        description="Analyze a project repository and publish its DESIGN.md.",
        executor=WORKFLOW_NAME,
        version_label="1.0.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "files", "store", "Project Files", "checked out in an isolated sandbox"
                ),
                DiagramNode(
                    "describe",
                    "step",
                    "Describe the product design",
                    "Codex, only DESIGN.md, 30 min by default",
                ),
                DiagramNode(
                    "design",
                    "store",
                    "DESIGN.md in project Files",
                    "one commit at the root, at most 1 MB",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Design document",
                    "observed design kept apart from advice",
                ),
            ),
            edges=(
                DiagramEdge("files", "describe"),
                DiagramEdge("describe", "design"),
                DiagramEdge("design", "receipt"),
            ),
        ),
    ),
    BuiltinWorkflow(
        id=PROJECT_MEMORY_WORKFLOW_ID,
        key=PROJECT_MEMORY_WORKFLOW_NAME,
        public_mcp=PublicMCPExposure("start_project_memory", destructive=True, open_world=False),
        title="Garden project memory",
        description="Consolidate durable project outputs into the project wiki.",
        executor=PROJECT_MEMORY_WORKFLOW_NAME,
        version_label="1.1.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "outputs",
                    "store",
                    "Recent run outputs in Files",
                    "last 20 succeeded runs, up to 700 KB",
                ),
                DiagramNode(
                    "product",
                    "store",
                    "Product section of the index",
                    "Feature and Code maps, never rewritten",
                ),
                DiagramNode(
                    "garden",
                    "step",
                    "Rewrite the memory index",
                    "one model call, every source cited",
                ),
                DiagramNode(
                    "index",
                    "store",
                    "Memory index in project Files",
                    "wiki/INDEX.md, Product section put back",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Project memory updated",
                    "later scans read it, not raw outputs",
                ),
            ),
            edges=(
                DiagramEdge("outputs", "garden"),
                DiagramEdge("garden", "index"),
                DiagramEdge("product", "index", "call", "kept verbatim"),
                DiagramEdge("index", "receipt"),
            ),
        ),
    ),
    BuiltinWorkflow(
        id=SCAN_REPORT_WORKFLOW_ID,
        key=SCAN_REPORT_WORKFLOW_NAME,
        public_mcp=PublicMCPExposure("start_project_scan", destructive=True, open_world=True),
        title="Scan project",
        description=(
            "Review durable project knowledge against the system scanning guide and publish "
            "SCAN.md."
        ),
        executor=SCAN_REPORT_WORKFLOW_NAME,
        version_label="1.2.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "guide", "store", "Tin's scanning guide", "system wiki, pinned commit per run"
                ),
                DiagramNode(
                    "memory", "store", "Project memory", "wiki/INDEX.md, else last 20 run outputs"
                ),
                DiagramNode(
                    "collect",
                    "step",
                    "Collect the sources",
                    "plus connection status, 200 KB in all",
                ),
                DiagramNode(
                    "write", "step", "Write the scan", "one model call, facts, risks, next actions"
                ),
                DiagramNode(
                    "report",
                    "store",
                    "Scan in project Files",
                    "reports/SCAN.md, cites every source",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Scan ready in Activity",
                    "one commit, replaces the last scan",
                ),
            ),
            edges=(
                DiagramEdge("guide", "collect"),
                DiagramEdge("memory", "collect"),
                DiagramEdge("collect", "write"),
                DiagramEdge("write", "report"),
                DiagramEdge("report", "receipt"),
            ),
        ),
        prerequisites=(
            WorkflowPrerequisite(
                kind="artifact",
                level="recommended",
                path=MEMORY_INDEX_PATH,
                producer=PROJECT_MEMORY_WORKFLOW_NAME,
                reason="Project memory gives the scan durable context instead of raw source runs.",
            ),
        ),
        uses_system_wiki=True,
    ),
    BuiltinWorkflow(
        id=SITE_HEALTH_WORKFLOW_ID,
        key=SITE_HEALTH_WORKFLOW_NAME,
        public_mcp=PublicMCPExposure(
            "start_site_health_improvement", destructive=True, open_world=True
        ),
        title="Improve site health",
        description=(
            "Retired: Change the website fixes every finding of an organic audit in one pull "
            "request. Saved schedules of this workflow keep running: it "
            "inspects one public site against its GitHub repository, makes one bounded "
            "mechanical improvement and opens a pull request for review."
        ),
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="2.4.0",
        system=ORGANIC_TRAFFIC_SYSTEM,
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "repo", "surface", "GitHub repository", "pinned snapshot and its open PRs"
                ),
                DiagramNode(
                    "inspect",
                    "step",
                    "Inspect the live page",
                    "traced to its source in the repository",
                ),
                DiagramNode(
                    "change", "step", "Make one bounded fix", "1 file by default, 3 at most"
                ),
                DiagramNode(
                    "no_change",
                    "ghost",
                    "No change proposed",
                    "nothing evidenced, or already in a PR",
                ),
                DiagramNode(
                    "verify",
                    "step",
                    "Run the checks",
                    "repo checks, then Tin reruns git diff --check",
                ),
                DiagramNode(
                    "pull_request",
                    "surface",
                    "Unmerged pull request",
                    "opened by Tin, merged only by you",
                ),
                DiagramNode(
                    "receipt", "receipt", "Receipt in Files", "reports/site-health, PR linked"
                ),
            ),
            edges=(
                DiagramEdge("repo", "inspect"),
                DiagramEdge("inspect", "change"),
                DiagramEdge("inspect", "no_change", "call", "nothing to fix"),
                DiagramEdge("change", "verify"),
                DiagramEdge("verify", "pull_request"),
                DiagramEdge("pull_request", "receipt"),
                DiagramEdge("no_change", "receipt"),
            ),
        ),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "site_url": {
                    "type": "string",
                    "format": "uri",
                    "pattern": "^https://",
                    "minLength": 1,
                    "maxLength": 500,
                    "title": "Public site URL",
                    "description": "The HTTPS page to inspect before proposing a repository fix.",
                    "x-tin-ui": {"control": "text", "order": 10},
                },
                "focus": {
                    "type": "string",
                    "enum": ["automatic", "accessibility", "technical_seo", "reliability"],
                    "default": "automatic",
                    "title": "Focus",
                    "x-tin-ui": {"control": "select", "order": 20},
                },
                "change_budget": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 3,
                    "default": 1,
                    "title": "Maximum files",
                    "description": "A strict cap; the workflow should use fewer when possible.",
                    "x-tin-ui": {"control": "counter", "order": 30},
                },
                "context": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Optional context",
                    "description": (
                        "Known constraints or an issue to prioritize without widening scope."
                    ),
                    "x-tin-ui": {"control": "textarea", "order": 40},
                },
            },
            "required": ["project_id", "site_url"],
        },
        integration_requirements=(
            IntegrationRequirement(
                provider_key=GITHUB_PROVIDER,
                capabilities=(
                    "contents.read",
                    "contents.write",
                    "pull_requests.read",
                    "pull_requests.write",
                ),
                required=True,
            ),
        ),
        procedure=CodexProcedureSource(
            root=Path(__file__).parents[2] / "codex_procedures" / SITE_HEALTH_WORKFLOW_NAME,
            entry_skill="site-health-improvement",
            github_pull_request=GitHubPullRequestProcedure(
                receipt_path_template="reports/site-health/{run_id}.md",
                verification_commands=(content_repository_delivery.CHECK_COMMAND,),
                max_files=3,
                allow_no_change=True,
            ),
        ),
    ),
    BuiltinWorkflow(
        id=VISIBILITY_AUDIT_WORKFLOW_ID,
        key=VISIBILITY_AUDIT_WORKFLOW_NAME,
        # Hidden from discovery, so it has no ChatGPT plugin tool either; saved
        # configurations keep running.
        title="Audit AI visibility",
        description=(
            "Retired: the organic audit measures AI visibility on the buyer prompt panel's "
            "questions. Saved schedules keep running: measure whether Luna finds and recommends "
            "a chosen target across five target-blind buyer questions, then publish "
            "AI_VISIBILITY.md."
        ),
        executor=VISIBILITY_AUDIT_WORKFLOW_NAME,
        version_label="1.3.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "sources",
                    "store",
                    "Project memory and integrations",
                    "else last 20 run outputs, 200 KB in all",
                ),
                DiagramNode(
                    "panel",
                    "step",
                    "Write five buyer questions",
                    "one model call, none may name the target",
                ),
                DiagramNode(
                    "web",
                    "step",
                    "Ask each with web search",
                    "Luna, 5 calls, up to 3 searches each",
                ),
                DiagramNode(
                    "probe", "step", "Ask each without tools", "Luna, 5 calls, model knowledge only"
                ),
                DiagramNode(
                    "score",
                    "step",
                    "Score where the target appears",
                    "one model call, from found to top choice",
                ),
                DiagramNode(
                    "files",
                    "store",
                    "Audit in project Files",
                    "AI_VISIBILITY.md and raw evidence.json",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Bottleneck and next moves",
                    "1 to 3 moves, one commit, no review",
                ),
            ),
            edges=(
                DiagramEdge("sources", "panel"),
                DiagramEdge("panel", "web"),
                DiagramEdge("panel", "probe"),
                DiagramEdge("web", "score"),
                DiagramEdge("probe", "score"),
                DiagramEdge("score", "files"),
                DiagramEdge("files", "receipt"),
            ),
        ),
        system=ORGANIC_TRAFFIC_SYSTEM,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "target": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 200,
                    "default": "this project",
                    "title": "Target",
                    "description": (
                        "Product, company, domain, or URL to audit. Keep “this project” to "
                        "derive it from durable project context."
                    ),
                    "x-tin-ui": {"control": "text", "order": 10},
                },
            },
            "required": ["project_id", "target"],
        },
    ),
    BuiltinWorkflow(
        id=WEEKLY_BRIEF_WORKFLOW_ID,
        key=WEEKLY_BRIEF_WORKFLOW_NAME,
        public_mcp=PublicMCPExposure("start_weekly_brief", destructive=True, open_world=False),
        title="Create a weekly project brief",
        description=(
            "Summarize what moved, what needs attention, and the smallest useful next steps "
            "from this project's durable week of activity."
        ),
        executor=WEEKLY_BRIEF_WORKFLOW_NAME,
        version_label="1.1.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "context", "store", "Context and memory", "context files, memory, integrations"
                ),
                DiagramNode(
                    "week", "store", "Last 7 days of work", "runs and activity, analytics first"
                ),
                DiagramNode("collect", "step", "Collect the sources", "16 KB each, 220 KB in all"),
                DiagramNode(
                    "write", "step", "Write the brief", "one model call, Tin adds the sources"
                ),
                DiagramNode(
                    "brief", "store", "Dated brief in Files", "reports/weekly, named by period end"
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Brief ready in Activity",
                    "evidence.json pins sources and model",
                ),
            ),
            edges=(
                DiagramEdge("context", "collect"),
                DiagramEdge("week", "collect"),
                DiagramEdge("collect", "write"),
                DiagramEdge("write", "brief"),
                DiagramEdge("brief", "receipt"),
            ),
        ),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "detail": {
                    "type": "string",
                    "enum": ["concise", "standard"],
                    "default": "concise",
                    "title": "Detail",
                    "x-tin-ui": {"control": "select", "order": 10},
                },
                "include_open_items": {
                    "type": "boolean",
                    "default": True,
                    "title": "Include open items",
                    "x-tin-ui": {"control": "segmented", "order": 20},
                },
                "focus": {
                    "type": "string",
                    "maxLength": 240,
                    "default": "",
                    "title": "Optional focus",
                    "description": "A topic to emphasize without excluding the rest of the week.",
                    "x-tin-ui": {"control": "text", "order": 30},
                },
            },
            "required": ["project_id"],
        },
    ),
    BuiltinWorkflow(
        id=PROJECT_TASK_WORKFLOW_ID,
        key=PROJECT_TASK_WORKFLOW_NAME,
        title="One-off project task",
        description=(
            "Use an isolated Codex task when the founder asks Tin to inspect, research, or change "
            "project files and no narrower registered workflow fits."
        ),
        executor=PROJECT_TASK_WORKFLOW_NAME,
        version_label="1.0.0",
        kind="task",
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "instruction": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 8000,
                    "description": "The concrete one-off task to perform for this project.",
                },
                "title": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 120,
                    "description": "A short human-readable title for the task.",
                },
            },
            "required": ["project_id", "instruction", "title"],
        },
    ),
    BuiltinWorkflow(
        id=RESEARCH_DEEP_DIVE_WORKFLOW_ID,
        key=RESEARCH_DEEP_DIVE_WORKFLOW_NAME,
        public_mcp=PublicMCPExposure("start_deep_research", destructive=True, open_world=True),
        title="Research a question deeply",
        description=(
            "Test a project question and its upstream assumptions against current, "
            "source-backed evidence."
        ),
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.1.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "context", "store", "Project files", "read first, so known work is not redone"
                ),
                DiagramNode(
                    "frame",
                    "step",
                    "Frame the question in layers",
                    "Codex, 15 minutes, premise before execution",
                ),
                DiagramNode("web", "surface", "Web sources", "primary first, every claim linked"),
                DiagramNode(
                    "reassess",
                    "step",
                    "Reassess after each layer",
                    "a failed premise stops what depends on it",
                ),
                DiagramNode(
                    "report",
                    "store",
                    "Report in project Files",
                    "300 KB at most, RESEARCH_DEEP_DIVE.md in reports",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Research report",
                    "answer first, open questions, nothing sent",
                ),
            ),
            edges=(
                DiagramEdge("context", "frame"),
                DiagramEdge("frame", "web"),
                DiagramEdge("web", "reassess"),
                DiagramEdge("reassess", "web", "call", "next layer"),
                DiagramEdge("reassess", "report"),
                DiagramEdge("report", "receipt"),
            ),
        ),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "question": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 4000,
                    "title": "Research question",
                    "description": "The decision, claim, or uncertainty the report should resolve.",
                    "x-tin-ui": {"control": "textarea", "order": 10},
                },
                "depth": {
                    "type": "string",
                    "enum": ["focused", "standard", "extensive"],
                    "default": "standard",
                    "title": "Depth",
                    "x-tin-ui": {"control": "select", "order": 20},
                },
                "audience": {
                    "type": "string",
                    "maxLength": 240,
                    "default": "Project founders and decision-makers",
                    "title": "Audience",
                    "x-tin-ui": {"control": "text", "order": 30},
                },
                "known_assumptions": {
                    "type": "string",
                    "maxLength": 4000,
                    "default": "",
                    "title": "Known assumptions",
                    "description": "Claims to test, not facts the report should accept blindly.",
                    "x-tin-ui": {"control": "textarea", "order": 40},
                },
                "constraints": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Scope constraints",
                    "description": "Geography, date range, exclusions, or other hard boundaries.",
                    "x-tin-ui": {"control": "textarea", "order": 50},
                },
            },
            "required": ["project_id", "question"],
        },
        procedure=CodexProcedureSource(
            root=Path(__file__).parents[2] / "codex_procedures" / RESEARCH_DEEP_DIVE_WORKFLOW_NAME,
            entry_skill="research-deep-dive",
            output_path=RESEARCH_DEEP_DIVE_PATH,
            output_max_bytes=300_000,
        ),
    ),
    BuiltinWorkflow(
        id=CONTENT_DIAGRAM_WORKFLOW_ID,
        key=CONTENT_DIAGRAM_WORKFLOW_NAME,
        public_mcp=PublicMCPExposure("start_content_diagram", destructive=True, open_world=False),
        title="Create a diagram",
        description=(
            "Turn a process or system into one clear diagram using approved brand guidance. "
            "Its source stays editable in project Files."
        ),
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="2.3.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "brand",
                    "store",
                    "Brand guide and DESIGN.md",
                    "active palette and shape, when present",
                ),
                DiagramNode(
                    "draw", "step", "Draw the diagram", "Codex, Mermaid, at most 15 minutes"
                ),
                DiagramNode(
                    "inspect",
                    "step",
                    "Render and inspect both themes",
                    "light and dark, at most two repairs",
                ),
                DiagramNode(
                    "diagram", "store", "Diagram in project Files", "diagrams folder, at most 64 KB"
                ),
                DiagramNode(
                    "review", "gate", "Review the diagram", "no deadline, it stays on hold"
                ),
                DiagramNode(
                    "receipt", "receipt", "Approved diagram", "source stays editable in Files"
                ),
            ),
            edges=(
                DiagramEdge("brand", "draw"),
                DiagramEdge("draw", "inspect"),
                DiagramEdge("inspect", "draw", "call", "needs repair"),
                DiagramEdge("inspect", "diagram"),
                DiagramEdge("diagram", "review"),
                DiagramEdge("review", "receipt", "signal", "approved"),
            ),
        ),
        review_policy=CONTENT_DIAGRAM_REVIEW_POLICY,
        schedule_modes=("on_demand",),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "brief": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 4000,
                    "title": "What should it show?",
                    "description": "Describe the process, system, or argument to make visible.",
                    "x-tin-ui": {"control": "textarea", "order": 10},
                },
                "slug": {
                    "type": "string",
                    "pattern": "^[a-z0-9]+(?:-[a-z0-9]+)*$",
                    "minLength": 1,
                    "maxLength": 80,
                    "title": "Filename",
                    "description": "Lowercase words separated by hyphens.",
                    "x-tin-ui": {"control": "text", "order": 20},
                },
                "direction": {
                    "type": "string",
                    "enum": ["LR", "TD"],
                    "default": "LR",
                    "title": "Overall arrangement",
                    "description": "Groups inside a composition can use their own direction.",
                    "x-tin-ui": {"control": "select", "order": 30},
                },
                "context": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Optional context",
                    "description": "Facts or language the diagram should preserve.",
                    "x-tin-ui": {"control": "textarea", "order": 40},
                },
            },
            "required": ["project_id", "brief", "slug"],
        },
        procedure=CodexProcedureSource(
            root=Path(__file__).parents[2] / "codex_procedures" / CONTENT_DIAGRAM_WORKFLOW_NAME,
            entry_skill="content-diagram",
            output_path_template="diagrams/{slug}.mmd",
            output_media_type="text/vnd.mermaid",
            output_validator=TIN_DIAGRAM_BRANDED_VALIDATOR,
            output_max_bytes=64_000,
        ),
    ),
    BuiltinWorkflow(
        id=EMAIL_SHORTLIST_WORKFLOW_ID,
        key=EMAIL_SHORTLIST_WORKFLOW_NAME,
        # Email outreach stays off the public plugin (/mcp/plugins).
        title="Build an email outreach shortlist",
        description=(
            "Review the connected Gmail and Calendar history to create a bounded, "
            "evidence-backed outreach shortlist in project Files."
        ),
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.0.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "gmail", "surface", "Your Gmail", "read only, 365 days back by default"
                ),
                DiagramNode(
                    "calendar",
                    "surface",
                    "Your Google Calendar",
                    "meetings, if Calendar context is on",
                ),
                DiagramNode(
                    "rank", "step", "Pick and rank people", "Codex, by objective, skips bulk mail"
                ),
                DiagramNode(
                    "shortlist",
                    "store",
                    "Shortlist in project Files",
                    "SHORTLIST.csv, 50 rows by default",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Shortlist to review",
                    "nothing sent, every row starts as review",
                ),
            ),
            edges=(
                DiagramEdge("gmail", "rank"),
                DiagramEdge("calendar", "rank"),
                DiagramEdge("rank", "shortlist"),
                DiagramEdge("shortlist", "receipt"),
            ),
        ),
        system=OUTREACH_SYSTEM,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "objective": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 2000,
                    "title": "Outreach objective",
                    "description": "Who should be shortlisted and why now?",
                    "x-tin-ui": {"control": "textarea", "order": 10},
                },
                "lookback_days": {
                    "type": "integer",
                    "minimum": 7,
                    "maximum": 730,
                    "default": 365,
                    "title": "Lookback days",
                    "x-tin-ui": {"control": "counter", "order": 20},
                },
                "target_count": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 50,
                    "title": "Maximum candidates",
                    "x-tin-ui": {"control": "counter", "order": 30},
                },
                "selection_notes": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Selection notes",
                    "description": "Relationships, exclusions, or signals to prioritize.",
                    "x-tin-ui": {"control": "textarea", "order": 40},
                },
                "include_calendar": {
                    "type": "boolean",
                    "default": True,
                    "title": "Use Calendar context",
                    "x-tin-ui": {"control": "segmented", "order": 50},
                },
            },
            "required": ["project_id", "objective"],
        },
        integration_requirements=(
            IntegrationRequirement(
                provider_key=GOOGLE_WORKSPACE_PROVIDER,
                capabilities=("gmail.messages.read", "calendar.events.read"),
                required=True,
            ),
        ),
        procedure=CodexProcedureSource(
            root=Path(__file__).parents[2] / "codex_procedures" / EMAIL_SHORTLIST_WORKFLOW_NAME,
            entry_skill="email-shortlist",
            output_path=EMAIL_SHORTLIST_PATH,
            output_media_type="text/csv",
            output_validator=EMAIL_SHORTLIST_VALIDATOR,
            output_max_bytes=250_000,
        ),
    ),
    BuiltinWorkflow(
        id=EMAIL_CAMPAIGN_WORKFLOW_ID,
        key=EMAIL_CAMPAIGN_WORKFLOW_NAME,
        # Email outreach stays off the public plugin (/mcp/plugins).
        title="Run an email outreach campaign",
        description=(
            "Snapshot selected shortlist recipients and exact email copy for approval, then "
            "send with reply-aware follow-up timers."
        ),
        executor=EMAIL_CAMPAIGN_WORKFLOW_NAME,
        version_label="1.1.0",
        prerequisites=(
            WorkflowPrerequisite(
                kind="artifact",
                level="required",
                path=EMAIL_SHORTLIST_PATH,
                producer=EMAIL_SHORTLIST_WORKFLOW_NAME,
                reason="The campaign sends only to rows marked selected in the shortlist.",
            ),
        ),
        system=OUTREACH_SYSTEM,
        review_policy=EMAIL_CAMPAIGN_REVIEW_POLICY,
        schedule_modes=("on_demand",),
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "plan", "store", "Campaign plan in Files", "selected shortlist rows, exact copy"
                ),
                DiagramNode(
                    "approve", "gate", "Approve the campaign", "nothing sends until you approve"
                ),
                DiagramNode(
                    "send", "step", "Send from your Gmail", "60 s apart, 25 a day, 09:00 to 17:00"
                ),
                DiagramNode(
                    "wait",
                    "wait",
                    "Wait, then check for a reply",
                    "4 days by default, if a follow-up is set",
                ),
                DiagramNode("follow_up", "step", "Send the follow-up", "same thread, same pacing"),
                DiagramNode(
                    "receipt", "receipt", "Delivery ledger", "one row per recipient and email"
                ),
            ),
            edges=(
                DiagramEdge("plan", "approve"),
                DiagramEdge("approve", "send", "signal", "approved"),
                DiagramEdge("send", "wait"),
                DiagramEdge("wait", "follow_up", "signal", "no reply"),
                DiagramEdge("wait", "receipt", "signal", "replied"),
                DiagramEdge("follow_up", "receipt"),
            ),
        ),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "subject": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 300,
                    "title": "Subject",
                    "description": "Use {{name}} for the recipient's name.",
                    "x-tin-ui": {"control": "text", "order": 10},
                },
                "body": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 20000,
                    "title": "Email",
                    "description": "The exact initial message. Use {{name}} when useful.",
                    "x-tin-ui": {"control": "textarea", "order": 20},
                },
                "follow_up_body": {
                    "type": "string",
                    "maxLength": 20000,
                    "default": "",
                    "title": "Optional follow-up",
                    "description": "Sent only when Tin finds no reply.",
                    "x-tin-ui": {"control": "textarea", "order": 30},
                },
                "follow_up_delay_days": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 30,
                    "default": 4,
                    "title": "Follow-up delay",
                    "x-tin-ui": {"control": "counter", "order": 40},
                },
                "send_interval_seconds": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 3600,
                    "default": 60,
                    "title": "Seconds between recipients",
                    "description": "Minimum pacing between initial sends in this campaign.",
                    "x-tin-ui": {"control": "counter", "order": 50},
                },
                "daily_send_cap": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 200,
                    "default": 25,
                    "title": "Daily send cap",
                    "description": "Shared safety cap for this connected sender account.",
                    "x-tin-ui": {"control": "counter", "order": 60},
                },
                "send_window_start": {
                    "type": "string",
                    "pattern": "^(?:[01]\\d|2[0-3]):[0-5]\\d$",
                    "default": "09:00",
                    "title": "Send after",
                    "x-tin-ui": {"control": "text", "order": 70},
                },
                "send_window_end": {
                    "type": "string",
                    "pattern": "^(?:[01]\\d|2[0-3]):[0-5]\\d$",
                    "default": "17:00",
                    "title": "Stop sending at",
                    "x-tin-ui": {"control": "text", "order": 80},
                },
                "send_timezone": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 100,
                    "default": "UTC",
                    "title": "Send timezone",
                    "description": "An IANA timezone such as Europe/Berlin.",
                    "x-tin-ui": {"control": "text", "order": 90},
                },
            },
            "required": ["project_id", "subject", "body"],
        },
        integration_requirements=(
            IntegrationRequirement(
                provider_key=GOOGLE_WORKSPACE_PROVIDER,
                capabilities=(
                    "gmail.messages.send",
                    "gmail.messages.read",
                    "gmail.history.read",
                ),
                required=True,
            ),
        ),
    ),
    BuiltinWorkflow(
        id=QA_SIGNUP_WALKTHROUGH_WORKFLOW_ID,
        key=QA_SIGNUP_WALKTHROUGH_WORKFLOW_NAME,
        public_mcp=PublicMCPExposure("start_signup_walkthrough", destructive=True, open_world=True),
        title="Walk the signup as a new user",
        description=(
            "Sign up for your product as a stranger with a Tin-owned test account, verify the "
            "email, reach first activation, and report every break along the way."
        ),
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.3.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "identity",
                    "step",
                    "Create a test identity",
                    "new +tin alias of your Gmail, random password",
                ),
                DiagramNode(
                    "signup",
                    "step",
                    "Sign up as a stranger",
                    "Codex in one browser, 30 minutes at most",
                ),
                DiagramNode(
                    "mail", "surface", "Your Gmail", "verification mail, polled up to 3 minutes"
                ),
                DiagramNode(
                    "activate",
                    "step",
                    "Reach first activation",
                    "core action once, a card trial is cancelled",
                ),
                DiagramNode(
                    "signin", "step", "Sign out and back in", "marks the account active or blocked"
                ),
                DiagramNode(
                    "report",
                    "store",
                    "Report in project Files",
                    "reports/qa/signup per host, no password",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Signup report",
                    "activation reached or not, each break quoted",
                ),
            ),
            edges=(
                DiagramEdge("identity", "signup"),
                DiagramEdge("signup", "mail"),
                DiagramEdge("mail", "activate"),
                DiagramEdge("activate", "signin"),
                DiagramEdge("signin", "report"),
                DiagramEdge("signup", "report", "call", "at a wall"),
                DiagramEdge("report", "receipt"),
            ),
        ),
        system=PRODUCT_QA_SYSTEM,
        schedule_modes=("on_demand",),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "product_url": {
                    "type": "string",
                    "format": "uri",
                    "minLength": 8,
                    "maxLength": 2000,
                    "title": "Product URL",
                    "description": "The landing page a new user arrives at.",
                    "x-tin-ui": {"control": "text", "order": 10},
                },
                "notes": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Notes for the walkthrough",
                    "description": "Where the free trial lives, what first activation means, "
                    "or anything a stranger would not know.",
                    "x-tin-ui": {"control": "textarea", "order": 20},
                },
            },
            "required": ["project_id", "product_url"],
        },
        integration_requirements=(
            IntegrationRequirement(
                provider_key=GOOGLE_WORKSPACE_PROVIDER,
                capabilities=("gmail.messages.read",),
                required=True,
            ),
        ),
        procedure=CodexProcedureSource(
            root=Path(__file__).parents[2]
            / "codex_procedures"
            / QA_SIGNUP_WALKTHROUGH_WORKFLOW_NAME,
            entry_skill="signup-walkthrough",
            output_path_template=SIGNUP_WALKTHROUGH_PATH_TEMPLATE,
            output_validator=SIGNUP_WALKTHROUGH_VALIDATOR,
            output_max_bytes=200_000,
            sandbox=SandboxProfile(
                profile=BROWSER_SANDBOX_PROFILE,
                timeout_seconds=1800,
                egress=OPEN_SANDBOX_EGRESS,
            ),
            identity=True,
        ),
    ),
    BuiltinWorkflow(
        id=PRODUCT_CODE_MAP_WORKFLOW_ID,
        key=PRODUCT_CODE_MAP_WORKFLOW_NAME,
        public_mcp=PublicMCPExposure("start_product_code_map", destructive=True, open_world=False),
        title="Map the product from its code",
        description=(
            "Read the connected GitHub repository and write the Code map section of project "
            "memory: every user-facing surface with its exposure, plans and gating, "
            "integrations, and tech stack, each cited to file and line."
        ),
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.0.1",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "repo",
                    "surface",
                    "GitHub repository",
                    "read-only snapshot of the default branch",
                ),
                DiagramNode(
                    "orient", "step", "Read the stack", "README, manifests, deploy config, 10 files"
                ),
                DiagramNode(
                    "routes",
                    "step",
                    "List routes and navigation",
                    "Codex, 30 minutes, 60 to 300 files by depth",
                ),
                DiagramNode(
                    "guards",
                    "step",
                    "Find who reaches each surface",
                    "one of five statuses, from the guard read",
                ),
                DiagramNode(
                    "section",
                    "store",
                    "Code map in project memory",
                    "wiki/INDEX.md, 16 KB, rest kept as it was",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Project memory updated",
                    "nothing changed in your repository",
                ),
            ),
            edges=(
                DiagramEdge("repo", "orient"),
                DiagramEdge("orient", "routes"),
                DiagramEdge("routes", "guards"),
                DiagramEdge("guards", "section"),
                DiagramEdge("section", "receipt"),
            ),
        ),
        system=PRODUCT_QA_SYSTEM,
        schedule_modes=("on_demand", "weekly"),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "focus": {
                    "type": "string",
                    "maxLength": 500,
                    "default": "",
                    "title": "Focus",
                    "description": (
                        "An area, route, or module to read first and most deeply. Leave empty "
                        "to map evenly."
                    ),
                    "x-tin-ui": {"control": "text", "order": 10},
                },
                "depth": {
                    "type": "string",
                    "enum": ["focused", "standard", "extensive"],
                    "default": "standard",
                    "title": "Depth",
                    "x-tin-ui": {"control": "select", "order": 20},
                },
            },
            "required": ["project_id"],
        },
        integration_requirements=(
            IntegrationRequirement(
                provider_key=GITHUB_PROVIDER,
                capabilities=("contents.read",),
                required=True,
            ),
        ),
        procedure=CodexProcedureSource(
            root=Path(__file__).parents[2] / "codex_procedures" / PRODUCT_CODE_MAP_WORKFLOW_NAME,
            entry_skill="product-code-map",
            output_path=MEMORY_INDEX_PATH,
            output_validator=MEMORY_SECTION_VALIDATOR,
            output_max_bytes=100_000,
            output_section=OutputSection(
                parent=MEMORY_SECTION_PARENT, heading=CODE_MAP_SECTION, max_bytes=16_000
            ),
            github_workspace=GitHubRepositoryWorkspace(),
            sandbox=SandboxProfile(timeout_seconds=1800),
        ),
    ),
    BuiltinWorkflow(
        id=PRODUCT_DEEP_DIVE_WORKFLOW_ID,
        key=PRODUCT_DEEP_DIVE_WORKFLOW_NAME,
        public_mcp=PublicMCPExposure("start_product_deep_dive", destructive=True, open_world=True),
        title="Map what the product actually does",
        description=(
            "Read the docs, sign in and use your product with a Tin-owned account, reconcile "
            "with the code map, and write the Feature map section of project memory with "
            "evidence on every feature."
        ),
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.1.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "claims",
                    "store",
                    "Code map and signup report",
                    "read first, as claims to verify",
                ),
                DiagramNode(
                    "docs",
                    "step",
                    "Read what the product says",
                    "landing, pricing, docs, 6 to 20 pages by depth",
                ),
                DiagramNode(
                    "getin",
                    "step",
                    "Sign in with the test account",
                    "the walkthrough's account, codes from Gmail",
                ),
                DiagramNode(
                    "product",
                    "surface",
                    "Your product, logged in",
                    "Codex, 60 minutes, 12 to 50 screens by depth",
                ),
                DiagramNode(
                    "reconcile",
                    "step",
                    "Reconcile docs, code and live",
                    "live only when it was seen working",
                ),
                DiagramNode(
                    "section",
                    "store",
                    "Feature map in project memory",
                    "wiki/INDEX.md, 24 KB, rest kept as it was",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Project memory updated",
                    "tin-qa test records listed, none deleted",
                ),
            ),
            edges=(
                DiagramEdge("claims", "docs"),
                DiagramEdge("docs", "getin"),
                DiagramEdge("getin", "product"),
                DiagramEdge("product", "reconcile"),
                DiagramEdge("getin", "reconcile", "call", "at a wall"),
                DiagramEdge("reconcile", "section"),
                DiagramEdge("section", "receipt"),
            ),
        ),
        prerequisites=(
            WorkflowPrerequisite(
                kind="identity",
                level="required",
                reuse="active",
                host_input="product_url",
                producer=QA_SIGNUP_WALKTHROUGH_WORKFLOW_NAME,
                reason="The deep dive reuses the test account the signup walkthrough created.",
            ),
            WorkflowPrerequisite(
                kind="run",
                level="required",
                workflow=QA_SIGNUP_WALKTHROUGH_WORKFLOW_NAME,
                match=("product_host",),
                reason="The newest signup report gives the signup path, onboarding order and walls",
            ),
            WorkflowPrerequisite(
                kind="artifact",
                level="recommended",
                path=MEMORY_INDEX_PATH,
                section=CODE_MAP_SECTION,
                producer=PRODUCT_CODE_MAP_WORKFLOW_NAME,
                reason="The Code map adds the code lens; without it the map has docs and live only",
            ),
        ),
        system=PRODUCT_QA_SYSTEM,
        schedule_modes=("on_demand",),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "product_url": {
                    "type": "string",
                    "format": "uri",
                    "minLength": 8,
                    "maxLength": 2000,
                    "title": "Product URL",
                    "description": "The landing page a new user arrives at.",
                    "x-tin-ui": {"control": "text", "order": 10},
                },
                "docs_urls": {
                    "type": "string",
                    "maxLength": 4000,
                    "default": "",
                    "title": "Docs, pricing, and changelog URLs",
                    "description": (
                        "One URL per line. Leave empty to find them from the landing page."
                    ),
                    "x-tin-ui": {"control": "textarea", "order": 20},
                },
                "depth": {
                    "type": "string",
                    "enum": ["focused", "standard", "extensive"],
                    "default": "standard",
                    "title": "Depth",
                    "x-tin-ui": {"control": "select", "order": 30},
                },
                "notes": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Notes",
                    "description": (
                        "What the core action is, where gated areas live, or anything a "
                        "stranger would not know. Never credentials."
                    ),
                    "x-tin-ui": {"control": "textarea", "order": 40},
                },
            },
            "required": ["project_id", "product_url"],
        },
        integration_requirements=(
            IntegrationRequirement(
                provider_key=GOOGLE_WORKSPACE_PROVIDER,
                capabilities=("gmail.messages.read",),
                required=True,
            ),
        ),
        procedure=CodexProcedureSource(
            root=Path(__file__).parents[2] / "codex_procedures" / PRODUCT_DEEP_DIVE_WORKFLOW_NAME,
            entry_skill="product-deep-dive",
            output_path=MEMORY_INDEX_PATH,
            output_validator=MEMORY_SECTION_VALIDATOR,
            output_max_bytes=100_000,
            output_section=OutputSection(
                parent=MEMORY_SECTION_PARENT, heading=FEATURE_MAP_SECTION, max_bytes=24_000
            ),
            sandbox=SandboxProfile(
                profile=BROWSER_SANDBOX_PROFILE,
                timeout_seconds=3600,
                egress=OPEN_SANDBOX_EGRESS,
            ),
            identity=TestIdentityPolicy(create=True, reuse=IDENTITY_REUSE_ACTIVE),
        ),
    ),
    BuiltinWorkflow(
        id=QA_PRODUCT_AUDIT_WORKFLOW_ID,
        key=QA_PRODUCT_AUDIT_WORKFLOW_NAME,
        public_mcp=PublicMCPExposure("start_product_audit", destructive=True, open_world=True),
        title="Audit the product feature by feature",
        description=(
            "Exercise every feature in the project's Feature map as a user with a Tin-owned "
            "account and report what works, what is broken, and what to improve, with "
            "reproducible evidence."
        ),
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.1.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "map",
                    "store",
                    "Feature map from memory",
                    "known gaps first, then the core action",
                ),
                DiagramNode(
                    "getin",
                    "step",
                    "Sign in with the test account",
                    "the walkthrough's account, codes from Gmail",
                ),
                DiagramNode(
                    "product",
                    "surface",
                    "Your product, logged in",
                    "Codex, 60 minutes, 10 to 60 features by depth",
                ),
                DiagramNode(
                    "exercise",
                    "step",
                    "Exercise each feature once",
                    "tin-qa data, submit once, nothing deleted",
                ),
                DiagramNode(
                    "checks",
                    "step",
                    "Run the cross-cutting checks",
                    "dead links, console, forms, observe only",
                ),
                DiagramNode(
                    "report",
                    "store",
                    "Audit in project Files",
                    "reports/qa/audit, findings blocker first",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Product audit",
                    "what works, what broke, what to fix first",
                ),
            ),
            edges=(
                DiagramEdge("map", "getin"),
                DiagramEdge("getin", "product"),
                DiagramEdge("product", "exercise"),
                DiagramEdge("exercise", "checks"),
                DiagramEdge("getin", "checks", "call", "at a wall"),
                DiagramEdge("checks", "report"),
                DiagramEdge("report", "receipt"),
            ),
        ),
        prerequisites=(
            WorkflowPrerequisite(
                kind="identity",
                level="required",
                reuse="active",
                host_input="product_url",
                producer=QA_SIGNUP_WALKTHROUGH_WORKFLOW_NAME,
                reason="The audit signs in with the test account the signup walkthrough created.",
            ),
            WorkflowPrerequisite(
                kind="run",
                level="required",
                workflow=QA_SIGNUP_WALKTHROUGH_WORKFLOW_NAME,
                match=("product_host",),
                reason="The newest signup report gives the signup path, onboarding order and walls",
            ),
            WorkflowPrerequisite(
                kind="artifact",
                level="required",
                path=MEMORY_INDEX_PATH,
                section=FEATURE_MAP_SECTION,
                producer=PRODUCT_DEEP_DIVE_WORKFLOW_NAME,
                reason="The Feature map is the audit checklist and scope names one of its areas.",
            ),
        ),
        system=PRODUCT_QA_SYSTEM,
        schedule_modes=("on_demand",),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "product_url": {
                    "type": "string",
                    "format": "uri",
                    "minLength": 8,
                    "maxLength": 2000,
                    "title": "Product URL",
                    "description": "The landing page a new user arrives at.",
                    "x-tin-ui": {"control": "text", "order": 10},
                },
                "scope": {
                    "type": "string",
                    "maxLength": 200,
                    "default": "all",
                    "title": "Scope",
                    "description": (
                        "`all`, or one area name exactly as it appears in the Feature map."
                    ),
                    "x-tin-ui": {"control": "text", "order": 20},
                },
                "depth": {
                    "type": "string",
                    "enum": ["focused", "standard", "extensive"],
                    "default": "standard",
                    "title": "Depth",
                    "x-tin-ui": {"control": "select", "order": 30},
                },
                "notes": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Notes",
                    "description": (
                        "Known problem areas, what to check first, or anything a stranger "
                        "would not know. Never credentials."
                    ),
                    "x-tin-ui": {"control": "textarea", "order": 40},
                },
            },
            "required": ["project_id", "product_url"],
        },
        integration_requirements=(
            IntegrationRequirement(
                provider_key=GOOGLE_WORKSPACE_PROVIDER,
                capabilities=("gmail.messages.read",),
                required=True,
            ),
        ),
        procedure=CodexProcedureSource(
            root=Path(__file__).parents[2] / "codex_procedures" / QA_PRODUCT_AUDIT_WORKFLOW_NAME,
            entry_skill="product-audit",
            output_path_template=PRODUCT_AUDIT_PATH_TEMPLATE,
            output_validator=PRODUCT_AUDIT_VALIDATOR,
            output_max_bytes=300_000,
            sandbox=SandboxProfile(
                profile=BROWSER_SANDBOX_PROFILE,
                timeout_seconds=3600,
                egress=OPEN_SANDBOX_EGRESS,
            ),
            identity=TestIdentityPolicy(create=True, reuse=IDENTITY_REUSE_ACTIVE),
        ),
    ),
    BuiltinWorkflow(
        id=CREATIVE_CHARACTER_WORKFLOW_ID,
        key=CREATIVE_CHARACTER_WORKFLOW_NAME,
        public_mcp=PublicMCPExposure("start_brand_character", destructive=True, open_world=True),
        title="Design a brand character",
        description=(
            "Use when the founder has an explicit brand-design need. "
            "Design a vector mascot as an animatable SVG "
            "character in project Files (three mouth shapes, a blink, and a payoff "
            "expression), ready to narrate demo videos and appear in marketing. Tin reads the "
            "product page and project memory itself and asks one model for the drawing; about "
            "two minutes, no sandbox."
        ),
        executor=CREATIVE_CHARACTER_WORKFLOW_NAME,
        version_label="1.2.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "page", "surface", "Your product page", "if given: public HTTPS, 3 stylesheets"
                ),
                DiagramNode(
                    "memory", "store", "Project memory", "first 8,000 characters of the index"
                ),
                DiagramNode(
                    "draw", "step", "Draw the character", "one GPT-6 Sol call, an animatable SVG"
                ),
                DiagramNode(
                    "check",
                    "step",
                    "Check and refine the drawing",
                    "up to 2 repair calls, then 1 refine call",
                ),
                DiagramNode(
                    "file",
                    "store",
                    "Character in project Files",
                    "characters/name.svg, under 64 KB",
                ),
                DiagramNode(
                    "review", "gate", "Review the character", "no deadline, it stays on hold"
                ),
                DiagramNode(
                    "receipt", "receipt", "Approved character", "a demo video can narrate with it"
                ),
            ),
            edges=(
                DiagramEdge("page", "draw"),
                DiagramEdge("memory", "draw"),
                DiagramEdge("draw", "check"),
                DiagramEdge("check", "file"),
                DiagramEdge("file", "review"),
                DiagramEdge("review", "receipt", "signal", "approved"),
            ),
        ),
        prerequisites=(
            WorkflowPrerequisite(
                kind="artifact",
                level="recommended",
                path=MEMORY_INDEX_PATH,
                producer=PROJECT_MEMORY_WORKFLOW_NAME,
                reason="Project memory grounds the character in the product's positioning.",
            ),
        ),
        system=CREATIVE_STUDIO_SYSTEM,
        review_policy=CHARACTER_REVIEW_POLICY,
        schedule_modes=("on_demand",),
        model_route=CHARACTER_MODEL_ROUTE,
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "slug": {
                    "type": "string",
                    "pattern": "^[a-z0-9]+(?:-[a-z0-9]+)*$",
                    "minLength": 1,
                    "maxLength": 80,
                    "title": "Character name",
                    "description": "Lowercase words separated by hyphens; the file name.",
                    "x-tin-ui": {"control": "text", "order": 10},
                },
                "brief": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Brief",
                    "description": (
                        "Who the character is: species or object, personality, what it "
                        "holds or wears. Leave empty to let Tin derive it from the product."
                    ),
                    "x-tin-ui": {"control": "textarea", "order": 20},
                },
                "product_url": {
                    "type": "string",
                    "maxLength": 500,
                    "default": "",
                    "title": "Product page",
                    "description": "A public HTTPS page Tin reads for audience, tone, and colors.",
                    "x-tin-ui": {"control": "text", "order": 30},
                },
                "notes": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Notes",
                    "description": "Colors to keep or avoid, references, things it must not be.",
                    "x-tin-ui": {"control": "textarea", "order": 40},
                },
            },
            "required": ["project_id", "slug"],
        },
    ),
    BuiltinWorkflow(
        id=CREATIVE_PRODUCT_DEMO_WORKFLOW_ID,
        key=CREATIVE_PRODUCT_DEMO_WORKFLOW_NAME,
        public_mcp=PublicMCPExposure("start_product_demo", destructive=True, open_world=True),
        title="Make a product demo video",
        description=(
            "Capture the founder's live product at phone size and render a smooth 9:16 "
            "short-form demo video (TikTok, Reels, Shorts) with a pain hook, voiceover, "
            "word-synced captions, tap and scroll motion, and an optional narrating "
            "character from project Files."
        ),
        executor=CODEX_PROCEDURE_EXECUTOR,
        version_label="1.1.1",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "pages",
                    "surface",
                    "Your live product pages",
                    "public only, no sign-up, forms or buying",
                ),
                DiagramNode(
                    "capture",
                    "step",
                    "Script and capture the screens",
                    "Codex, phone-size keyframes, 1 hour cap",
                ),
                DiagramNode(
                    "voice", "step", "Record the voiceover", "24 lines and 3,000 characters a run"
                ),
                DiagramNode(
                    "render",
                    "step",
                    "Render and check the video",
                    "1080x1920, 8 to 90 s, character if named",
                ),
                DiagramNode(
                    "video", "store", "Video in project Files", "demos/name.mp4, at most 16 MB"
                ),
                DiagramNode("review", "gate", "Watch the video", "no deadline, it stays on hold"),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Approved demo video",
                    "an MP4 in Files, Tin posts nothing",
                ),
            ),
            edges=(
                DiagramEdge("pages", "capture"),
                DiagramEdge("capture", "voice"),
                DiagramEdge("voice", "render"),
                DiagramEdge("render", "video"),
                DiagramEdge("video", "review"),
                DiagramEdge("review", "receipt", "signal", "approved"),
            ),
        ),
        prerequisites=(
            WorkflowPrerequisite(
                kind="artifact",
                level="required",
                path="characters/{character}.svg",
                producer=CREATIVE_CHARACTER_WORKFLOW_NAME,
                reason="The demo animates the named character; design it first or leave it empty.",
            ),
            WorkflowPrerequisite(
                kind="artifact",
                level="recommended",
                path=MEMORY_INDEX_PATH,
                section=FEATURE_MAP_SECTION,
                producer=PRODUCT_DEEP_DIVE_WORKFLOW_NAME,
                reason="Claims come from the Feature map; without it the script uses page text.",
            ),
        ),
        system=CREATIVE_STUDIO_SYSTEM,
        review_policy=DEMO_VIDEO_REVIEW_POLICY,
        schedule_modes=("on_demand",),
        input_schema={
            "type": "object",
            "additionalProperties": False,
            "properties": {
                "project_id": {"type": "string", "format": "uuid"},
                "slug": {
                    "type": "string",
                    "pattern": "^[a-z0-9]+(?:-[a-z0-9]+)*$",
                    "minLength": 1,
                    "maxLength": 80,
                    "title": "Video name",
                    "description": "Lowercase words separated by hyphens; the file name.",
                    "x-tin-ui": {"control": "text", "order": 10},
                },
                "product_url": {
                    "type": "string",
                    "format": "uri",
                    "minLength": 1,
                    "maxLength": 2048,
                    "title": "Product URL",
                    "description": "The public page the demo starts on.",
                    "x-tin-ui": {"control": "text", "order": 20},
                },
                "angle": {
                    "type": "string",
                    "maxLength": 1000,
                    "default": "",
                    "title": "Angle",
                    "description": (
                        "The pain or moment the hook should name and the one thing to "
                        "show. Leave empty to let Tin pick from project memory."
                    ),
                    "x-tin-ui": {"control": "textarea", "order": 30},
                },
                "character": {
                    "type": "string",
                    "pattern": "^(?:[a-z0-9]+(?:-[a-z0-9]+)*)?$",
                    "maxLength": 80,
                    "default": "",
                    "title": "Character",
                    "description": (
                        "Name of a character in project Files (characters/<name>.svg) to "
                        "narrate the video. Empty means captions only."
                    ),
                    "x-tin-ui": {"control": "text", "order": 40},
                },
                "voice": {
                    "type": "string",
                    "enum": list(STUDIO_VOICES),
                    "default": STUDIO_VOICES[0],
                    "title": "Voice",
                    "x-tin-ui": {"control": "select", "order": 50},
                },
                "backdrop": {
                    "type": "string",
                    "enum": ["mesh", "brand", "aurora", "paper", "bold"],
                    "default": "mesh",
                    "title": "Backdrop",
                    "x-tin-ui": {"control": "select", "order": 60},
                },
                "language": {
                    "type": "string",
                    "maxLength": 40,
                    "default": "English (US)",
                    "title": "Language",
                    "description": "Spoken language of the voiceover, for example English (US).",
                    "x-tin-ui": {"control": "text", "order": 70},
                },
                "notes": {
                    "type": "string",
                    "maxLength": 2000,
                    "default": "",
                    "title": "Notes",
                    "description": "Pages to visit, claims to avoid, a call to action to end on.",
                    "x-tin-ui": {"control": "textarea", "order": 80},
                },
            },
            "required": ["project_id", "slug", "product_url"],
        },
        procedure=CodexProcedureSource(
            root=Path(__file__).parents[2]
            / "codex_procedures"
            / CREATIVE_PRODUCT_DEMO_WORKFLOW_NAME,
            entry_skill="product-demo-video",
            output_path_template="demos/{slug}.mp4",
            output_media_type=DEMO_VIDEO_MEDIA_TYPE,
            output_validator=DEMO_VIDEO_VALIDATOR,
            output_max_bytes=MAX_DEMO_VIDEO_BYTES,
            sandbox=SandboxProfile(
                profile=STUDIO_SANDBOX_PROFILE,
                timeout_seconds=3600,
                egress=OPEN_SANDBOX_EGRESS,
            ),
        ),
    ),
    BuiltinWorkflow(
        id=GROWTH_ONBOARDING_WORKFLOW_ID,
        key=growth_onboarding.KEY,
        title="Start here: onboard this business",
        description=(
            "Part 1: your agent fills the form from the codebase and the founder's two answers, "
            "and Tin writes the plan: the marketing systems ranked, what is usable in Tin, and "
            "what Tin would run for each. Part 2: the founder says in their words what Tin "
            "takes on and connects what it needs; Tin then sets those systems up as schedules "
            "and first runs and tells them what runs, what to expect and where to watch."
        ),
        executor=growth_onboarding.KEY,
        version_label="1.1.0",
        system=START_HERE_SYSTEM,
        agent_only=True,
        review_policy=GROWTH_ONBOARDING_REVIEW_POLICY,
        schedule_modes=("on_demand",),
        input_schema=growth_onboarding.INPUT_SCHEMA,
    ),
    BuiltinWorkflow(
        id=GROWTH_ONBOARDING_PLAN_WORKFLOW_ID,
        key=GROWTH_ONBOARDING_PLAN_WORKFLOW_NAME,
        title="Start here: plan how Tin grows this business",
        description=(
            "From the product URL when there is one, the systems and notes your agent fills "
            "from the codebase, "
            "and the founder's multiple-choice constraints, read the site and any memory and "
            "write one plan: the marketing systems ranked for this business, which are usable "
            "in Tin today, a proposed scope, and what Tin would run system by system. Run "
            "inside Start here: onboard this business to have Tin set the picks up."
        ),
        # An LLM flow: code owns the sequence, scoring, availability and rendering; models supply
        # judgment. It replaced a Codex procedure that spent most of four minutes typing the file.
        executor=growth_plan.KEY,
        version_label="3.1.0",
        system=START_HERE_SYSTEM,
        agent_only=True,
        schedule_modes=("on_demand",),
        input_schema=growth_onboarding.INPUT_SCHEMA,
    ),
    BuiltinWorkflow(
        id=PAID_ADS_ASSESSMENT_WORKFLOW_ID,
        key=paid_ads.KEY,
        public_mcp=PublicMCPExposure("start_ads_assessment", destructive=True, open_world=True),
        title="Assess paid ads for this business",
        description=(
            "Decide whether Google Search ads fit: a verdict, the constraint that binds it, a "
            "scorecard and a rough campaign shape from Keyword Planner, DataForSEO, Search "
            "Console when connected and the site. Advisory only; nothing is created or spent "
            "on ads."
        ),
        # An LLM flow: code owns economics, scoring, the verdict and rendering; five bounded
        # model steps read evidence, label keywords, diagnose history and shape the campaign.
        executor=paid_ads.KEY,
        version_label="0.2.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "read",
                    "step",
                    "Read your answers and the site",
                    "earlier runs, Search Console if connected",
                ),
                DiagramNode(
                    "profile",
                    "step",
                    "Profile the business, pick seeds",
                    "model, up to 15 seeds and 6 competitors",
                ),
                DiagramNode(
                    "planner",
                    "surface",
                    "Google Keyword Planner",
                    "ideas, then volume for up to 40 keywords",
                ),
                DiagramNode(
                    "dataforseo", "surface", "DataForSEO", "CPC, up to 3 bid forecasts and 5 SERPs"
                ),
                DiagramNode(
                    "score",
                    "step",
                    "Label keywords, score in code",
                    "40 per model call, verdict set by code",
                ),
                DiagramNode(
                    "write",
                    "step",
                    "Write the reasons and campaign",
                    "held inside code's budget and CPA ranges",
                ),
                DiagramNode(
                    "files",
                    "store",
                    "Assessment in project Files",
                    "ASSESSMENT.md, keywords.csv, evidence.json",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Verdict and binding constraint",
                    "advisory, nothing created or spent on ads",
                ),
            ),
            edges=(
                DiagramEdge("read", "profile"),
                DiagramEdge("read", "files", "call", "not now, no research"),
                DiagramEdge("profile", "planner"),
                DiagramEdge("planner", "dataforseo"),
                DiagramEdge("dataforseo", "score"),
                DiagramEdge("score", "write"),
                DiagramEdge("write", "files"),
                DiagramEdge("files", "receipt"),
            ),
        ),
        system=PAID_ADS_SYSTEM,
        schedule_modes=("on_demand",),
        input_schema=paid_ads.INPUT_SCHEMA,
        prerequisites=(
            WorkflowPrerequisite(
                kind="run",
                level="recommended",
                workflow=GROWTH_ONBOARDING_PLAN_WORKFLOW_NAME,
                via_input="onboarding_run_id",
                reason="The Start here plan's answers prefill the business profile.",
            ),
            WorkflowPrerequisite(
                kind="run",
                level="recommended",
                workflow=KEYWORD_KEY,
                via_input="keyword_run_id",
                reason="A keyword plan supplies seeds and competitors the assessment reuses.",
            ),
            WorkflowPrerequisite(
                kind="run",
                level="recommended",
                workflow=AUDIT_KEY,
                via_input="audit_run_id",
                reason="An audit supplies landing-page facts the readiness score uses.",
            ),
        ),
        integration_requirements=(
            IntegrationRequirement(GSC_PROVIDER, ("search_analytics.read",), required=False),
            IntegrationRequirement(GITHUB_PROVIDER, ("contents.read",), required=False),
        ),
    ),
    BuiltinWorkflow(
        id=PAID_ADS_LAUNCH_WORKFLOW_ID,
        key=paid_ads_launch.KEY,
        public_mcp=PublicMCPExposure("start_ads_launch", destructive=True, open_world=True),
        title="Launch a Google Ads campaign",
        description=(
            "Turn an assessment's campaign shape into one live Google Search campaign in your "
            "own Ads account. Creates nothing until you approve the exact plan."
        ),
        # An LLM flow with one approval: code decides the structure, budget and bids; model
        # steps write the ads and the founder brief; the founder approves before any write.
        executor=paid_ads_launch.KEY,
        version_label="0.1.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "check",
                    "step",
                    "Read the assessment and account",
                    "link, billing, currency, conversions, page tag",
                ),
                DiagramNode(
                    "plan",
                    "step",
                    "Set budget, bids and groups",
                    "code only, account currency at the ECB rate",
                ),
                DiagramNode(
                    "tracking",
                    "step",
                    "Prepare tracking first",
                    "a conversion action, tag PR if GitHub writes",
                ),
                DiagramNode(
                    "write",
                    "step",
                    "Write the ads and the brief",
                    "3 model steps, 12 headlines per ad group",
                ),
                DiagramNode(
                    "review",
                    "gate",
                    "Approve the Google Ads step",
                    "nothing happens in Google Ads until then",
                ),
                DiagramNode(
                    "ads",
                    "surface",
                    "Your Google Ads account",
                    "campaign switched on, or a conversion action",
                ),
                DiagramNode(
                    "none",
                    "ghost",
                    "Nothing created in Google Ads",
                    "if not ready, SETUP.md says what to fix",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Result in project Files",
                    "RESULT.md and campaign.json in ads/google",
                ),
            ),
            edges=(
                DiagramEdge("check", "plan", "call", "ready"),
                DiagramEdge("check", "tracking", "call", "tracking first"),
                DiagramEdge("check", "none", "call", "not ready"),
                DiagramEdge("plan", "write"),
                DiagramEdge("write", "review"),
                DiagramEdge("tracking", "review"),
                DiagramEdge("review", "ads", "signal", "approved"),
                DiagramEdge("review", "none", "signal", "you stop it"),
                DiagramEdge("ads", "receipt"),
            ),
        ),
        system=PAID_ADS_SYSTEM,
        review_policy=PAID_ADS_LAUNCH_REVIEW_POLICY,
        schedule_modes=("on_demand",),
        input_schema=paid_ads_launch.INPUT_SCHEMA,
        prerequisites=(
            WorkflowPrerequisite(
                kind="run",
                level="required",
                workflow=paid_ads.KEY,
                via_input="assessment_run_id",
                reason="The assessment's campaign shape and keywords are what gets launched.",
            ),
        ),
        integration_requirements=(
            IntegrationRequirement(ADS_PROVIDER, ("campaigns.write",), required=True),
            IntegrationRequirement(
                GITHUB_PROVIDER,
                ("contents.read", "contents.write", "pull_requests.write"),
                required=False,
            ),
        ),
    ),
    BuiltinWorkflow(
        id=PAID_ADS_MONITOR_WORKFLOW_ID,
        key=paid_ads_monitor.KEY,
        public_mcp=PublicMCPExposure("start_ads_monitor", destructive=True, open_world=True),
        title="Check the Google Ads campaign",
        description=(
            "Read the launched campaign, add negatives from wasted search terms, pause "
            "disapproved ads and wasteful keywords on its own, and propose budget or bidding "
            "changes for your approval."
        ),
        executor=paid_ads_monitor.KEY,
        version_label="0.1.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "launch",
                    "store",
                    "Launch result in project Files",
                    "campaign.json, only for a live campaign",
                ),
                DiagramNode(
                    "campaign",
                    "surface",
                    "Your Google Ads campaign",
                    "7, 14 and 30 days, 500 costliest terms",
                ),
                DiagramNode(
                    "label",
                    "step",
                    "Label last week's search terms",
                    "one model step, five fixed labels",
                ),
                DiagramNode(
                    "decide",
                    "step",
                    "Decide by fixed rules",
                    "code only, no changes in the first 3 days",
                ),
                DiagramNode(
                    "auto",
                    "step",
                    "Make the automatic changes",
                    "20 negatives by default, pauses disapproved ads",
                ),
                DiagramNode(
                    "proposal",
                    "store",
                    "Proposal in project Files",
                    "budget or bidding, applied once you approve",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Check report in Files",
                    "changes, proposals and alerts, in ads/google",
                ),
            ),
            edges=(
                DiagramEdge("launch", "campaign"),
                DiagramEdge("campaign", "label"),
                DiagramEdge("label", "decide"),
                DiagramEdge("decide", "auto"),
                DiagramEdge("decide", "proposal", "call", "if one is due"),
                DiagramEdge("auto", "receipt"),
                DiagramEdge("proposal", "receipt"),
            ),
        ),
        system=PAID_ADS_SYSTEM,
        schedule_modes=("on_demand", "daily", "weekly"),
        input_schema=paid_ads_monitor.INPUT_SCHEMA,
        prerequisites=(
            WorkflowPrerequisite(
                kind="run",
                level="required",
                workflow=paid_ads_launch.KEY,
                via_input="launch_run_id",
                reason="The monitor looks after the campaign a launch created.",
            ),
        ),
        integration_requirements=(
            IntegrationRequirement(ADS_PROVIDER, ("campaigns.write",), required=True),
        ),
    ),
    BuiltinWorkflow(
        id=AWESOME_SUBMIT_WORKFLOW_ID,
        key=awesome_submit.KEY,
        public_mcp=PublicMCPExposure("start_awesome_submission", destructive=True, open_world=True),
        title="Submit to awesome lists",
        description=(
            "Take the lists an awesome lists run found, place your entry in each list's "
            "current file and show you every exact change. After you approve, Tin forks each "
            "list and opens one pull request or issue from your GitHub account. It never "
            "submits to the same list twice."
        ),
        # Code only: packets come from the report, placement is computed, one approval gates
        # every GitHub write, and each list has a project-wide receipt.
        executor=awesome_submit.KEY,
        version_label="1.0.0",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "report",
                    "store",
                    "Awesome lists report",
                    "latest run, top 5 or the lists you name",
                ),
                DiagramNode(
                    "place",
                    "step",
                    "Place your entry in each list",
                    "code, no model, skips lists sent before",
                ),
                DiagramNode(
                    "plan", "store", "Plan in project Files", "PLAN.md, each exact line and PR text"
                ),
                DiagramNode(
                    "approve", "gate", "Approve and send", "nothing is sent until you approve"
                ),
                DiagramNode(
                    "github",
                    "surface",
                    "Your GitHub account",
                    "a fork and PR, or an issue, per list",
                ),
                DiagramNode(
                    "receipt",
                    "receipt",
                    "Result in project Files",
                    "RESULT.md, never the same list twice",
                ),
            ),
            edges=(
                DiagramEdge("report", "place"),
                DiagramEdge("place", "plan"),
                DiagramEdge("plan", "approve"),
                DiagramEdge("approve", "github", "signal", "approved"),
                DiagramEdge("github", "receipt"),
            ),
        ),
        review_policy=AWESOME_SUBMIT_REVIEW_POLICY,
        system=OUTREACH_SYSTEM,
        schedule_modes=("on_demand",),
        input_schema=awesome_submit.INPUT_SCHEMA,
        integration_requirements=(
            IntegrationRequirement(
                GITHUB_USER_PROVIDER,
                ("forks.write", "public_pull_requests.write", "public_issues.write"),
                required=True,
            ),
        ),
    ),
    BuiltinWorkflow(
        id=PAYMENT_RECOVERY_WORKFLOW_ID,
        key=payment_recovery.KEY,
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "find",
                    "step",
                    "Find failed, unpaid invoices",
                    "Stripe read-only, then your recent mail",
                ),
                DiagramNode(
                    "draft",
                    "step",
                    "Draft one email per person",
                    "one model call, with Stripe's pay link",
                ),
                DiagramNode(
                    "approve", "gate", "Approve the emails", "all at once, sent from your Gmail"
                ),
                DiagramNode("send", "step", "Recheck and send", "skips any paid since, 15 s apart"),
                DiagramNode("expired", "ghost", "Closed unsent", "the plan stays in Files"),
                DiagramNode(
                    "receipt", "receipt", "Result in Files", "one receipt per invoice, 30-day hold"
                ),
            ),
            edges=(
                DiagramEdge("find", "draft"),
                DiagramEdge("draft", "approve"),
                DiagramEdge("approve", "send", "signal", "approved"),
                DiagramEdge("approve", "expired", "signal", "no answer in 6 days"),
                DiagramEdge("send", "receipt"),
                DiagramEdge("find", "receipt", "call", "nothing to recover"),
            ),
        ),
        public_mcp=PublicMCPExposure("start_payment_recovery", destructive=True, open_world=True),
        title="Recover failed payments",
        description=(
            "Find customers whose automatic Stripe payment failed and is still unpaid, and "
            "write each one a short personal email in your voice: their plan, why the card "
            "failed, their history with you and your latest mail with them, with Stripe's own "
            "payment link. After you approve, Tin checks each invoice again and sends only the "
            "unpaid ones from your Gmail. Runs weekly by default; a person is emailed at most "
            "once a month, and an unanswered Decision closes unsent after six days."
        ),
        # Code reads Stripe and the mailbox and checks every draft; one model step writes the
        # emails; one approval gates every send, and each invoice has a project-wide receipt.
        executor=payment_recovery.KEY,
        # 1.1.0: product scope, one email per person, weekly schedules and expiring Decisions.
        version_label="1.1.0",
        system=REVENUE_SYSTEM,
        review_policy=PAYMENT_RECOVERY_REVIEW_POLICY,
        # Stripe retries a card for two to four weeks; weekly catches a failure inside that.
        schedule_modes=("on_demand", "weekly", "monthly"),
        default_schedule={"cadence": "weekly", "weekdays": ["monday"], "local_time": "09:00"},
        input_schema=payment_recovery.INPUT_SCHEMA,
        integration_requirements=(
            IntegrationRequirement(
                STRIPE_PROVIDER,
                ("invoices.read", "subscriptions.read", "charges.read", "prices.read"),
                required=True,
            ),
            IntegrationRequirement(
                GOOGLE_WORKSPACE_PROVIDER,
                ("gmail.messages.send", "gmail.messages.read"),
                required=True,
            ),
        ),
    ),
    BuiltinWorkflow(
        id=connection_collection.WORKFLOW_ID,
        key=connection_collection.KEY,
        title="Collect connections",
        presentation=WorkflowDiagram(
            direction="TD",
            nodes=(
                DiagramNode(
                    "scope",
                    "step",
                    "Pin the search",
                    "Your whole network, or up to 3 friends",
                ),
                DiagramNode(
                    "ready",
                    "wait",
                    "Check LinkedIn connection",
                    "Use the saved permission and session",
                ),
                DiagramNode(
                    "read",
                    "surface",
                    "Read a result page",
                    "Cloud session or connected Chrome",
                ),
                DiagramNode(
                    "save",
                    "store",
                    "Save the accepted page",
                    "Check account, scope, order and limits",
                ),
                DiagramNode(
                    "backup", "step", "Recover in Chrome", "Cloud-preferred, confirmed cleanup only"
                ),
                DiagramNode(
                    "pause",
                    "wait",
                    "Pause for the account owner",
                    "Challenge, account change or rate limit",
                ),
                DiagramNode(
                    "files",
                    "receipt",
                    "Save collection files",
                    "Most mutual connections first",
                ),
            ),
            edges=(
                DiagramEdge("scope", "ready"),
                DiagramEdge("ready", "read", label="Ready to collect"),
                DiagramEdge("read", "save"),
                DiagramEdge("save", "read", label="Next page"),
                DiagramEdge("read", "backup", label="Recoverable cloud failure"),
                DiagramEdge("backup", "read"),
                DiagramEdge("read", "pause", label="Account needs attention"),
                DiagramEdge("pause", "read", "signal", "Resume if permitted"),
                DiagramEdge("save", "files", label="View exhausted or limit reached"),
            ),
        ),
        description=(
            "Collect your second-degree connections, with who you know in common: across your "
            "whole network, or through selected friends. Pick another project member's "
            "connected LinkedIn as the account to collect theirs in the cloud."
        ),
        executor=connection_collection.KEY,
        system=LINKEDIN_SYSTEM,
        version_label="v2.1",
        input_schema=connection_collection.INPUT_SCHEMA,
        schedule_modes=("on_demand",),
        integration_requirements=(
            IntegrationRequirement(
                provider_key=connection_collection.PROVIDER,
                capabilities=(connection_collection.CAPABILITY,),
            ),
        ),
    ),
)


# A published workflow keeps its executor. Each entry here is one reviewed exception: the key,
# the executor it was published with, and the executor that replaces it. Runs keep the executor
# they were created with; only runs created after the transition use the new one.
EXECUTOR_TRANSITIONS: dict[str, tuple[str, str]] = {
    growth_plan.KEY: (CODEX_PROCEDURE_EXECUTOR, growth_plan.KEY),
}


def executor_replaced_by(builtin_key: str, executor: str) -> str | None:
    """The published executor this built-in's executor is allowed to replace, if any."""
    previous, current = EXECUTOR_TRANSITIONS.get(builtin_key, (None, None))
    return previous if current == executor else None


PARENT_CHILD_KEYS: dict[str, tuple[str, ...]] = {
    # The world feed starts its judge at its own pinned revision.
    intel_world.KEY: (intel_judge.WORLD_JUDGE_KEY,),
    # A client's daily brief starts its analyst at its own pinned revision.
    intel_daily.KEY: (intel_judge.CLIENT_JUDGE_KEY,),
    # The weekly update starts its writer at its own pinned revision.
    weekly_update.KEY: (weekly_update.WRITER_KEY,),
    x_draft.KEY: tuple(x_draft.STEPS.values()),
    # The weekly page refresh is pinned beside the steps, so a run reads its exact definition.
    organic_system.KEY: (
        *dict.fromkeys(organic_system.STEPS.values()),
        organic_system.REFRESH_KEY,
        # v7 pins the two weekly measurement packages, with their code, beside the steps.
        *organic_system.MEASURE_STEPS.values(),
    ),
    growth_onboarding.KEY: tuple(growth_onboarding.STEPS.values()),
    # content.plan 1.0.0 starts its planning agent at the plan's own pinned revision.
    content_plan.KEY: (content_plan_agent.RESEARCH_KEY,),
}


def pinned_children(key: str) -> tuple[str, ...]:
    """Every workflow a parent's revision must carry: its children and theirs (the organic
    system runs content.plan, which starts its planning agent at the same revision)."""
    keys: list[str] = []
    for child in PARENT_CHILD_KEYS.get(key, ()):
        for item in (child, *pinned_children(child)):
            if item not in keys:
                keys.append(item)
    return tuple(keys)


def retries_failed_scheduled_runs(workflow_id: UUID) -> bool:
    """Whether a failed scheduled run of this built-in workflow starts once more on its own."""
    return any(
        builtin.id == workflow_id and builtin.retry_failed_scheduled_runs
        for builtin in BUILTIN_WORKFLOWS
    )


async def sync_builtin_workflows(
    *, database: Database, storage: CodeStorage, system_wiki: SystemWikiRef
) -> None:
    candidates = []
    for builtin in BUILTIN_WORKFLOWS:
        definition, resources = builtin.definition_and_files_with_wiki(system_wiki)
        canonical_bytes = (json.dumps(definition, indent=2, sort_keys=True) + "\n").encode()
        candidates.append(
            (builtin, definition, {builtin.definition_path: canonical_bytes, **resources})
        )
    candidates.extend(
        (package, package.definition, package.files) for package in await load_public_workflows()
    )
    if len({source.id for source, _, _ in candidates}) != len(candidates) or len(
        {source.key for source, _, _ in candidates}
    ) != len(candidates):
        raise RuntimeError("public workflow IDs and keys must be unique across the catalog")
    prepared = {}
    prerequisites: dict[str, tuple[WorkflowPrerequisite, ...]] = {}
    for builtin, definition, files in candidates:
        existing = await database.get_workflow(builtin.id)
        if existing and (existing.project_id is not None or existing.key != builtin.key):
            raise RuntimeError("built-in workflow ID belongs to a different workflow")
        if (
            existing
            and existing.current_commit_sha
            and (
                existing.executor
                not in {builtin.executor, executor_replaced_by(builtin.key, builtin.executor)}
                or existing.definition_repo_id != REGISTRY_REPO_ID
                or existing.definition_path != builtin.definition_path
            )
        ):
            raise RuntimeError("published workflow executor and source location cannot change")
        validate_input_schema(definition["input_schema"])
        if definition.get("presentation") is not None:
            validate_presentation(definition["presentation"])
        if definition.get("system") is not None and definition["system"] not in WORKFLOW_SYSTEM_IDS:
            raise ValueError(f"workflow {builtin.key} references an unknown system")
        parse_integration_requirements(definition.get("integration_requirements"))
        prerequisites[builtin.key] = parse_workflow_prerequisites(
            definition.get("prerequisites"), input_schema=definition["input_schema"]
        )
        prepared[builtin.key] = (
            existing,
            definition,
            files,
        )
    try:
        validate_prerequisite_graph(prerequisites)
    except ValueError as exc:
        raise RuntimeError(f"built-in workflow prerequisites are invalid: {exc}") from exc
    for parent in PARENT_CHILD_KEYS:
        if parent in prepared and (missing := set(pinned_children(parent)) - prepared.keys()):
            raise RuntimeError(f"workflow {parent} needs selected children: {sorted(missing)}")
    for system in WORKFLOW_SYSTEMS:
        await database.upsert_workflow_system(
            system_id=system.id,
            name=system.name,
            display_order=system.display_order,
        )
    for builtin, _, _ in candidates:
        existing, definition, files = prepared[builtin.key]
        if builtin.key in PARENT_CHILD_KEYS:
            # The parent's immutable revision must contain all of its exact child
            # definitions and resources, including on first publication or upgrade.
            files = dict(files)
            for child_key in pinned_children(builtin.key):
                files.update(prepared[child_key][2])
        commit_sha = await storage.publish_workflow_files(
            repo_id=REGISTRY_REPO_ID,
            branch="main",
            files=files,
            commit_message=f"Publish {builtin.key} v{builtin.version_label}",
            known_commit_sha=existing.current_commit_sha if existing else None,
        )
        await database.upsert_registry_workflow(
            workflow_id=builtin.id,
            key=builtin.key,
            title=builtin.title,
            description=builtin.description,
            executor=builtin.executor,
            replaces_executor=executor_replaced_by(builtin.key, builtin.executor),
            definition_repo_id=REGISTRY_REPO_ID,
            definition_path=builtin.definition_path,
            current_commit_sha=commit_sha,
            version_label=builtin.version_label,
            definition=definition,
        )
