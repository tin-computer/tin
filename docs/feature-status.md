# Feature status and release readiness

Current as of October 1, 2026. This is the current capability overview;
internal implementation plans and production acceptance records are not part of this source release.
“Implemented” does not mean enabled for every deployment, independently security-audited,
or verified in a fresh self-hosted installation. The live Registry supplies each workflow's
inputs, prerequisites and supported schedule modes.

## Implemented product capabilities

| Area | Available behavior | Boundary |
| --- | --- | --- |
| Dashboard and MCP | Project files, workflow discovery, saved configurations, runs, Activity and review share the same services. | Exact project membership is required; workspace administration does not grant sibling-project access. |
| Public ChatGPT plugin source | A separate `/mcp/plugins` resource exposes selected native and published package starts, existing saved configurations, results, review and stop tools through shared Tin services. | Existing accounts/projects only; no onboarding, private execution, connection setup or checkout. Source and fixture support; deployment, live ChatGPT/OAuth acceptance and public review remain pending. See [public plugin](public-plugin.md). |
| Built-in workflows | Context, research, visibility/site audits, keyword and content planning, a paid ads assessment (Google Search, advisory), an approval-gated Google Ads launch and a daily Google Ads monitor, style capture, drafting, diagrams, product QA, video and email outreach. | Provider configuration, connected resources and workflow-specific execution limits still apply. |
| Public workflow packages | Source validation and explicit maintainer registration for deterministic Python, multi-step managed-model Python, and Codex procedures. Catalog sync publishes pinned packages through the existing Registry. | Source support is not a production rollout. Unselected packages and shipped examples do not become customer workflows. Package runtime limits and normal billing still apply. |
| Connection collection | Every project can connect the Tin extension once, save collection permission and start resumable second-degree collection from Tin, across the member's whole network (cloud only, with keywords and a location) or through up to three friends, with who they know in common. | Cloud retains encrypted sessions for at most seven days and uses a separate E2B image. Extension 0.4.2 and the dedicated document-adapter image rebuild are required; live acceptance remains separate. Local Chrome must stay awake. See [contract](connection-collection.md). |
| Social planning and drafts | `social.content_plan` saves an editable plan; `social.post_batch` drafts a weekly batch from that plan and current notes, or repurposes one article. Dated batches preserve earlier files and help avoid reusing material. | Manual, reviewable X/LinkedIn drafts; no automatic posting or recurring schedule. Earlier saved definitions keep their contracts. See [scope and limits](social-post-batch.md). |
| X voice, drafts and publishing | `social.x_draft` sequences voice setup and composition under the X group; it reuses a matching guide, waits for any new guide approval, or drafts from project context without samples. `social.x_style` proposes an editable X guide; `social.x_compose` drafts one to six posts from current files and direction. Browser and MCP share draft feedback that automatically remembers clear X writing preferences, plus an exact preview and confirmation service for publishing one post with up to four images or one video. | Fixture-tested source support, including Postgres recovery. Requires an operator-configured X app and live acceptance. X credits are separate from Tin model billing. No scheduled posts, replies, threads or media generation. See [scope and setup](x-workflow.md). Code packages can also read public posts (recent search, one account's posts) through the `x.public.read` capability; see [Public X posts](project-api-connections.md#public-x-posts). Fixture-tested; no live acceptance yet. Connecting X asks for everything at once. The member who connected X can read its bookmarks, likes and Following feed over MCP (`read_x_bookmarks`, `read_x_likes`, `read_x_feed`); X's API has no For You feed. See [Bookmarks, likes and feed](x-workflow.md#bookmarks-likes-and-feed). The same member can follow and unfollow accounts and create, fill and read the account's Lists over MCP; see [Follows and Lists](x-workflow.md#follows-and-lists). Any project member can read one public account's posts over MCP (`read_x_user_posts`), with threads, metrics and X Articles; see [One account's posts](x-workflow.md#one-accounts-posts). Fixture-tested; no live acceptance yet. |
| Project files in code workflows | Public and private code packages read current project files through `ctx.files`, with no evidence slots, producer requirements or user revision selection. Each new run pins HEAD internally for retries. | Bounded read-only access to the owning project; workflow-specific approval remains necessary for delivery. Legacy evidence receipts remain supported. See [file reads](code-project-files.md). |
| Product analytics brief | Explicit public PostHog procedure package: ordered activation, trends, traffic, error signals and a screened breakdown. Manual, daily and weekly definitions reuse saved workflows. | One connected provider project; no identity joins, recommendations or external delivery. See [qualification limits](product-analytics-brief.md). Source registration is not deployment. |
| Leads and Campaigns | `/leads` lists everyone in People as a lead with a status (open, handed over, closed), filtered, sorted and paged in SQL; `/campaigns` holds LinkedIn campaigns with a sequence, people and replies, including the ones that began as a People tag. The same over MCP (`list_leads`, `update_leads`, campaign tools). | A sender's daily `outreach.linkedin_campaign` run (2.0.0) walks their campaign rows: it places leads, sets the week's request target, queues requests, sends messages and hands over replies. Fit goes from 0 to 100 and intent to 99; an open lead with a fit of 70 and an intent of 20 or more is a lead, the rest prospects. Fixture-tested; not yet run against a real LinkedIn account. See [Leads and Campaigns](leads-campaigns.md). |
| Visitor journeys | Public PostHog procedure package `product.visitor_journeys`: each day's people with their journeys, frictions (rage and dead clicks, errors, failures, stalls, loops) with the code behind them, delights, suggested actions and product changes. Keeps a map of the project's events and a friction ledger in its report; writes people who gave an email to People. The brief lists new users with where they work and their LinkedIn profile, from their email domain's site, a GitHub lookup, their own links and web search, kept only when tied to their own data (`look_up_new_people`, on by default). Manual, daily or weekly: a weekly run (`period: week`, set by a weekly schedule) reads 7 days against the 4 weeks before with a longer brief. | One connected provider project. Names only people with an email on their PostHog person; replays are linked, not read. Fixture-tested and checked against a real project's data; no real procedure run yet. |
| Brand and design capture | Public first-capture package inspects a website and optional repository or source packet, then proposes BRAND.md and DESIGN.md for one atomic approval. Existing compatible documents stay unchanged. | Fixture-tested source support; updated browser image and catalog sync required. No site edits or refresh. Diagrams consume pinned active guidance; other marketing consumers and custom-font rendering remain deferred. See [capture scope](brand-capture.md). |
| Run summaries and Slack | A supported workflow keeps a short, format-neutral summary on each run: visitor journals today, and code workflows that declare `code.output.summary`. A saved workflow can post it to up to three Slack channels (public, or private ones the app was added to) (`messaging.slack`, OAuth v2 bot token, post-only). Posts go out after the run succeeds, are marked sending before Slack is called, and are never resent when the outcome is unknown. See [the guide](run-summaries.md). | Needs an operator-created Slack app (`TIN_LITE_SLACK_OAUTH_CLIENT_ID`/`_SECRET`) and migration 079. Fixture-tested, including Postgres; no live Slack acceptance yet. No email notifications. |
| Stripe and PostHog connections | First-party read-only `payments.stripe` (founder-pasted restricted key, validated per resource) and `analytics.posthog` (OAuth with PKCE, one selected project, US/EU Cloud) connections. Registered operations return server-side projected records with cursor paging for code and procedure bindings; offline fakes support package tests. See [the guide](stripe-and-posthog-connections.md). | Reads only; HogQL limited to one bounded SELECT without OFFSET. PostHog needs `TIN_LITE_POSTHOG_OAUTH_ENABLED` and a public https origin. Fixture-tested; no live Stripe or PostHog acceptance yet. Self-hosted PostHog is not supported. |
| Request indexing | MCP's `request_indexing` and `get_indexing_requests` queue pages and read their receipts; an operator-run worker clicks Search Console's Request indexing in a signed-in Chrome and reports Google's answer; a full daily quota holds the property's queue until midnight Pacific. A daily blog post Tin merges (`content.blog_post` with `delivery: main`) is queued on its own ten minutes after the merge. See [the guide](search-indexing.md). | Only properties an operator opens to the project (`tin-lite search-indexing property`). One worker and one Google account per deployment. Tested on staging with a real request; no automatic trigger from website.change yet, and a blog post a person merges isn't queued. Blog queuing is fixture-tested only. |
| Bing Webmaster and Business Hub | MCP's `read_console`, `console_action` and `get_console_job` queue reads of a project's Bing Webmaster Tools site (summary, search performance, AI Performance citations, URL inspection, crawl issues, IndexNow, sitemaps) and ChatGPT Business Hub listing, and Bing URL and sitemap submissions; an operator-run worker answers them from a signed-in Chrome. See [the guide](console-worker.md). | Only sites an operator opens to the project (`tin-lite console site`). One worker and one signed-in account per console per deployment. Business Hub is read-only. Both consoles are read through their own pages' endpoints, which can change without notice. |
| Analytics (Agent Traffic) | Connection `analytics.agent_traffic` to Agent Traffic's edge service: set up from Start here's website address (or one address field), a card with waiting, live, quiet and needs-attention states read from a stored status, address changes sent again, durable Stop measuring removals retried after project deletion, workflow reads `site.status` and `report.read`, the Analytics page (Today, Yesterday, the last 7 days, each number against the period before) and MCP's `get_site_analytics`. Putting the line on the site: with GitHub, one `analytics` change in Decisions that website.change writes with Codex and holds to its pieces (the line, CSP entries, the reporter by SHA-256); without, the paste spot in the founder's site builder; the reporter's one paste on the card; `get_analytics_install` for coding agents. See [the guide](agent-traffic-connection.md). | Every project on a deployment that has the service token. The website.change path is fixture-tested; a remove can't delete the reporter's copy, so the founder deletes it. Setup's plan item and the weekly report are later steps. |
| AI Visibility | A project page of how often AI answer engines name and recommend the project, one stored week at a time: the week's score for answers with web search and for models without it, the trend across weeks, and a table of the panel's questions by engines whose cells open each answer's quote, search queries and sources. Stored in Postgres per project and week; the nav item shows once a week exists. See [the guide](ai-visibility.md). | `organic.ai_visibility` measures a week from the project's `ai-visibility/panel.json` on nine web engines, on demand or on a weekly schedule that measures every few weeks; Tin pays and only the Tin team starts it. Weeks can still be imported with `tin-lite import-ai-visibility`. No question editing in the product and no memory (search-off) engines in the measured weeks. |
| Agent Recs | A project tab of where Claude Code and Codex recommend the project: MCP test, search demand, open groups, volume and ease, simulated interventions, interventions, mentions to win and process setup, with Work's menu and dots. Read from the project's `agent-recs/` files (`recs.json` turns it on), so an agent changes it with a file commit and no deploy. See [the guide](agent-recs.md). | The research is written outside Tin by the Tin team; no collection, scoring or editing in Tin. Menu dots are set in the file, not by Work. |
| Services Tin holds the key for | `managed.pagespeed` (PageSpeed Insights `pagespeed.run`, CrUX `crux.query`; free) `managed.dataforseo` (live SERP organic, Labs keyword ideas/overview, Backlinks summary/referring domains; charged per call at DataForSEO's reported cost through the credit ledger) `managed.podscan` (podcast, episode and people search, guest appearances and charts; free to runs on Tin's flat subscription) and `managed.github` (`people.lookup`: the public GitHub account behind an email, for Visitor journeys' new people; free). Packages bind them like connected providers; no founder connection. See [the guide](project-api-connections.md#services-tin-holds-the-key-for). | Needs `TIN_LITE_PAGESPEED_API_KEY`, `DATAFORSEO_LOGIN`/`DATAFORSEO_PASSWORD` and `TIN_LITE_PODSCAN_API_KEY`; `TIN_LITE_GITHUB_LOOKUP_TOKEN` is optional (GitHub answers without it at its anonymous rate); Backlinks must be enabled on the DataForSEO account. Live endpoints only. DataForSEO reads are for `workflow.code`, not procedures. Fixture-tested; no live acceptance yet. |
| Workflow contributor gate | A `pull_request_target` check closes outside workflow pull requests unless the author's GitHub account is linked to a Tin user with GitHub connected on a non-personal project, Start here completed there and a succeeded run of the package's `custom.*` copy. Connecting GitHub records the authorizing GitHub account. See [contributing a workflow](contributing-workflows.md). | Needs `TIN_LITE_CONTRIBUTOR_CHECK_TOKEN` on the service and the matching repository secret and variable; the endpoint is absent otherwise. Accounts connected earlier must reconnect GitHub. Applies to pull requests opened after it ships. |
| Workflow creation and qualification | A repo-owned creator proposes packages and cases. Shared HTTP/MCP checks validate pinned files and assess existing run outputs and model costs; a CLI can start explicitly budgeted cases. | Creator installation uses private activation. No automatic publication, dashboard qualification editor or live analytics acceptance. Fixture checks do not establish model quality or measured cost. |
| Organic traffic system | The current parent (0.6.0, organic-traffic-v6) can plan, optionally fix what the audit found through website.change (`source: audit`; the rows wait for the founder), draft the next eligible planned item, wait for review/revisions and put the approved article on the site through website.change: merged once the required checks pass when approved with commit to main, otherwise a PR. It then saves a weekly schedule that drafts the next planned article, one review at a time. | GitHub delivery requires the selected connection. Without GitHub, or in draft-only mode, the approved Markdown remains in project Files. Only organic-traffic-v6, v7 and v8 remain; a run pinned to an older policy fails at preparation. Weekly drafts follow the program's delivery settings: with GitHub, an approved article goes to the site through website.change (a PR, merged by Tin when approved with commit to main); a refresh changes its approved lines. They pause when the plan runs out or the next article needs the founder. Plan dates alone publish nothing. |
| GitHub repositories | One website repository receives site changes; up to five code repositories (app, docs, SDK) are read by every procedure, read-only under `/home/user/repos/`. `growth.signup_source` and `growth.framework_starter` open their unmerged PRs in the app's repository when one is connected. See [GitHub repositories](github-repositories.md). | Tin never merges or commits to a code repository. Code workflows read the Code map rather than raw repositories. Fixture-tested; needs one real run with two repositories. |
| Website changes | `website.change` puts an approved article or answer page on the site at the founder's chosen route, fixes what the latest audit found (`source: audit`, site-fix-v5's rules), makes the redirects and noindex changes page decisions made (`planned`), and applies the copy fix `qa.feedback_to_fix` planned from public feedback once approved (`feedback`). Each audit fix, planned change or plan is a change row approved or declined once, in Decisions or over MCP. A page approved with commit to main, or approved rows, publish (Tin merges the PR once the repository's required checks pass, then checks the live site for fixes and redirects); anything else opens a PR. `preflight_website_change` previews each source and its judgment calls. See [website.change](website-change.md). | Deleting a page stays with the founder. organic.site_architecture, content.blog_index and the `blog_index` source refuse new starts and are kept for pinned runs. Agent-only. Protected paths are the shared auth pages, the project's protected pages (a setting with its history) and a per-run input. Fixture-tested; no live merge yet. |
| Content review | Read the draft, request changes in text, review a new revision and approve through dashboard or MCP. Generation notes stay separate from publishable copy. | Approval applies to the reviewed revision. PR delivery neither merges the PR nor publishes the website. |
| Saved schedules | Eligible definitions support daily or selected-weekday execution at a local time in an IANA timezone, with skip-overlap and bounded catch-up. | Not every workflow is schedulable. Paid scheduled occurrences need standing spending authority, not just a positive balance; hosted default policies include $50 per scheduled run ($10 for projects created before October 2, 2026). |
| Locked dashboard for browser sign-ups | A project with no workflow or run yet shows a locked dashboard: rail dimmed, one page that sends the person to their coding agent. Three steps follow the agent while the page is open (`GET /api/projects/{id}/agent-setup`, polled every 5 s while visible): the install line, which also starts the agent with "Set up Tin"; the agent's sign-in, ticked by its first project call or MCP-started run; and setup, ticked by the person's latest `growth.onboarding` run in any project they belong to. When that plan waits for picks or has finished, the tab moves to its project. Agent connection links and callbacks can finish the requested account and resource setup while the dashboard stays locked. `TIN_LITE_BROWSER_LOCK_ENABLED=false` turns it off. | Browser onboarding does not exist yet; the lock stands in for it. |
| One-off tasks | `project.task` has its own conversation, questions, pause/resume and exact-diff review. | It is not a reusable private code workflow or a replacement for the shared workflow engine. |

See [architecture](architecture.md), [content delivery](repository-aware-content-delivery.md), and the
[README](../README.md) for the product and execution contracts.

## Private workflows

Private packages live in project Files. A coding agent commits, validates and explicitly
activates an exact package revision through MCP. New saved configurations select the latest
active definition automatically; existing configurations and runs keep their selected version.
Editing files alone does not activate a workflow. Execution needs the isolated template plus
either the `TIN_LITE_PRIVATE_WORKFLOW_PROJECTS` allowlist or
`TIN_LITE_PRIVATE_WORKFLOWS_OPEN=true`, which admits every project and requires billing so each
run spends credits. Hosted billing enablement alone does not open private execution.

| Executor | Implemented | Not included |
| --- | --- | --- |
| `workflow.code` | Bounded Python, typed inputs, one durable text report/artifact, project file reads, optional managed model calls, project API connections, services Tin holds the key for (PageSpeed Insights/CrUX, DataForSEO live reads), and eligible daily, weekly or monthly schedules. | Arbitrary runtimes, raw secrets or direct SDK credentials in author code, recursive workflow starts, or delegation to a procedure. |
| Private `codex.procedure` | On-demand isolated procedures with declared project API connections, producing a bounded project artifact or an unmerged PR through the connected GitHub gateway. | Private procedure schedules, browser/Studio profiles, or a general one-command skill import. |

Code-only bounded execution uses no Tin credits. Managed model steps use hosted credits;
custom API, Stripe and PostHog requests use the connected provider account, which may charge
separately. The
trusted gateway inserts credentials; author code never receives the reusable key. Model access
uses Tin's server keys on hosted Tin and the operator's keys when self-hosted. The code
model contract currently admits only the explicitly registered OpenAI Luna and Astra routes;
the existence of Anthropic, Gemini and OpenRouter adapters does not enable arbitrary models
or prices.

Contributor contracts:
[activation](private-workflow-activation.md), [code execution](code-workflows.md),
[model steps](code-model-workflows.md), [API connections](project-api-connections.md),
[Stripe and PostHog connections](stripe-and-posthog-connections.md), and
[code schedules](code-workflow-schedules.md). Code-only calendar execution has been verified;
paid-model scheduling has fixture coverage, not production acceptance.

## Billing and model authentication

Hosted defaults are deployed: supported new Codex procedures, browser/Studio runs, the design
executor and interactive tasks use protected API runners. Native model calls and supported
supplier operations also record and settle usage. Studio includes its fal voice/transcription
costs, not just model tokens. Historical runs retain their pinned API or OAuth contract;
resuming old work does not silently change authentication or pricing.

SEC-04 now removes pooled OAuth support entirely. The broker, login cache handling,
refresh write-back and deployment login requirement are gone. New compute requires
protected API execution; saved artifacts and reviews retain their contracts. See [API-only execution](oauth-credential-security.md) for the execution contract
and operator verification.

Hosted welcome credits are $10 once per authenticated Tin user, pooled in their first joined
workspace—not per login or project. With hosted defaults enabled, project discovery enables
workflow charging for workspaces with established ownership and creates missing project
limits without overwriting existing limits. Both Start here workflows and their approved
initial setup children remain free; later independent or scheduled runs do not inherit that
exemption. Ordinary starts check a configured conservative cost estimate, fund provider
operations internally, and deduct actual verified usage. Users do not approve quotes or manage
holds. Uncertain usage is not treated as free or automatically purchased again.

Checkout supports Stripe live mode (`TIN_LITE_STRIPE_MODE=live`) at supplier list prices with
no markup; Tin pays for sandbox time. Until a deployment switches and passes a real top-up and
refund, it runs in test mode, where API usage still incurs real supplier costs. Self-hosted
customer billing defaults off; the operator still pays providers and infrastructure directly.
Four provider adapters exist, but a billed route needs explicit registration and pricing.

Promotional credits (a hackathon's $300) are claimed from a `?promo=<slug>` sign-up link
against an operator-opened campaign with a participant-list or open gate and a cap, or granted
one-off by `tin-lite grant-credits`; see [promotional credits](self-hosted-billing.md#promotional-credits).
Fixture-tested; no live acceptance yet.

Managed clients Tin bills outside the product use [invoiced workspaces](invoiced-billing.md): an
operator-only flag that skips the credit check and the Stripe top-up while metering and project
limits stay in place.

See [billing coverage](workflow-billing-coverage.md),
[Studio API and hosted defaults](studio-api-and-hosted-credits.md), and
[self-hosted billing](self-hosted-billing.md).

Public procedures have source support for [reviewed document pairs](reviewed-project-documents.md)
and optional read-only repository evidence. `brand.capture` is registered in source;
hosted acceptance still requires an updated sandbox image and catalog sync.

## Deferred product work

- Backlink planning and backlink-specific outreach are not a completed organic-system loop.
  Existing email campaigns are a separate capability.
- A visual node-graph editor, general skill import, arbitrary workflow runtimes, raw-key SDK
  execution and user-supplied model-key routing are not supported by the private pilot.
- Additional adapters/routes, automatic publishing, broader autonomy and experiment tracking
  need their own implementation and acceptance; they are not implied by workflow registration.

## Source release and self-hosting limits

The public repository starts from a reviewed source snapshot, without inherited private
history, branches or PRs. Contributor guidance, license notices and security reporting
are included. Release checks inspect the exact source tree and built distributions for
credentials, private artifacts and proprietary fonts; this is not an independent security
certification or proof of every live workflow.

Clean-clone self-hosting acceptance remains deferred. Configuration and billing-off paths
exist, but a usable .env.example and a fresh-install workflow run with operator-owned
API access have not been verified. The README is an engineering setup path, not a turnkey
installer. Provider configuration and deployment verification remain the operator's job.
