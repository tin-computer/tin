# Documentation

These guides are for contributing to Tin and operating your own deployment.
Internal proposals, design handoffs and production acceptance logs are archived
outside the source distribution. Current code and pinned workflow definitions
remain authoritative; older contract versions are retained for compatibility.

## Start here

- [Contributing](../CONTRIBUTING.md): local checks, integration contributions and PR review.
- [Architecture](architecture.md): execution, storage and access boundaries.
- [Feature status](feature-status.md): supported, operator-enabled and deferred capabilities.
- [Agent instructions](../AGENTS.md): implementation contracts and change safeguards.
- [Security](../SECURITY.md) and [repository policy](repository-policy.md).
- [API-only Codex execution](oauth-credential-security.md): protected execution,
  historical-run compatibility and operator verification.

## Self-hosting and operations

- [Engineering reference](engineering.md): configuration, local commands and service APIs.
- [Staging](staging.md): deploying a change end to end before production, and what it shares.
- [Alerts in Slack](ops-alerts.md): what clients should have got and didn't, and what broke
  at Tin: one issue and one Slack message per problem, and a morning digest.
- [Optional billing](self-hosted-billing.md), [billing coverage](workflow-billing-coverage.md),
  [invoiced workspaces](invoiced-billing.md) and [model accounting](model-service-accounting.md).
- [Authentication and integrations](auth-and-integrations.md),
  [GitHub repositories](github-repositories.md),
  [MCP authentication](clerk-agent-connection.md) and [domain configuration](app-domain-rollout.md).
- [Public ChatGPT plugin](public-plugin.md): existing-project tools, isolated OAuth resource,
  package source and public-review preparation.
- [MCP onboarding handoff](onboarding-mcp.md): access, first results, delivery and partial setup.
- [Agent harnesses](agent-harnesses.md): which harness and model run a procedure, and
  Antigravity on Gemini 4 Neon beside Codex.
- [Daily intelligence](daily-intelligence.md): the shared world feed and per-client briefs, the
  judges' `intel` command, and how to operate them;
  [choosing a client's sources](intel-sources-seed.md) with `intel.sources_seed`.
- [Weekly client update](weekly-client-update.md): the Monday Slack update for each client, its
  data pack, the Neon writer and how to set it up.
- [Codex API execution](codex-api-pilot.md), [isolated runtime](isolated-codex-runtime.md),
  [Studio execution](studio-api-and-hosted-credits.md), [worker lanes](activity-worker-lanes.md)
  and [procedures across restarts](procedure-restarts.md).
- [Publication recovery](procedure-publication-recovery.md),
  [scheduled review recovery](scheduled-review-recovery.md),
  [saved-output resolution](output-resolution.md) and [font serving](font-serving.md).

Self-hosting remains an engineering setup path. A clean-clone installation and
workflow run have not yet been verified; these guides do not imply a turnkey installer.
Deployment scripts can affect real infrastructure. Inspect and configure them for
your own accounts before use; ordinary contributor tests need no production credentials.

## Workflow and integration contributions

- [Built-in workflows](workflows.md): generated list with inputs and outputs.
- [Contributing a workflow](contributing-workflows.md): who can open a workflow pull request,
  the automatic contributor check and what we take.
- [Adding a workflow](adding-a-workflow.md) and [definition contracts](workflow-definition-foundation.md).
- [Creation and qualification](workflow-qualification.md): one creator package, versioned cases,
  static checks and explicitly budgeted evaluations using existing run evidence.
- [Public workflow packages](../workflow_packages/README.md): deterministic Python, multi-step
  managed-model Python and Codex procedures, with explicit maintainer registration.
- [Social planning and drafts](social-post-batch.md): an editable plan, weekly batches
  from project files, and article repurposing with the current writing guide.
- [LinkedIn drafts](linkedin-drafts.md): private workflow grouping and ordinary draft
  documents for choosing posts before a separate publishing step.
- [LinkedIn posting](linkedin-posting.md): the project's Zernio connection, the accounts Tin
  may post as, exact-post drafts, preview and publishing, and how staging reuses a profile.
- [X drafting and publishing](x-workflow.md): account connection, personal voice capture,
  project-file drafts and individually confirmed posts with images or video.
- [Project files in code workflows](code-project-files.md): direct reads of current files,
  optional caller inputs, and stable retries without a source or version picker.
- [Product analytics brief](product-analytics-brief.md): the public PostHog package and qualification limits.
- [Visitor journeys](visitor-journeys.md): a daily or weekly per-person read of PostHog, frictions and
  delights, the map and ledger it keeps, and the people it writes to People.
- [Private activation](private-workflow-activation.md), [code workflows](code-workflows.md),
  [managed model steps](code-model-workflows.md) and [code schedules](code-workflow-schedules.md).
- [Connection collection](connection-collection.md): project-bound Tin extension, local collection,
  candidate cloud runtime and fenced local backup.
- [Work](work.md): the Tin team's client work (streams, trackers and tasks) on the /work pages
  and over MCP; tracker files live in the team project's client-work/ folder.
- [People records](people-records.md): one lasting record per person, identifiers, values with
  lineage, the event timeline and forgetting.
- [Outreach numbers](outreach-numbers.md): what sent, accepted, replied and lead mean, and the one
  place every surface counts them.
- [Leads and Campaigns](leads-campaigns.md): People as leads with a status, the list read in SQL,
  and LinkedIn campaigns with a sequence, people and replies. Sending isn't built yet.
- [CRM lists in Leads](crm-sync.md): the Attio connection and the daily sync that brings the
  lists `crm/universes.yaml` maps into People, each person tagged with their universe.
- [Leads in HubSpot](hubspot-handover.md): the HubSpot connection and the run that adds open leads
  there, each with an owner, a note and a next step.
- [RB2B visitors](rb2b-webhook.md): each project's own RB2B webhook, and the run that keeps a
  visitor in People, reads their visit in PostHog and rates them against the ICP.
- [Circleback meetings](circleback-meetings.md): each project's Circleback webhook, and the
  meeting notes it files under `meetings/<folder>/` by who attended, then the tasks each
  client call puts on the Work board.
- [Growth Channel Reports](growth-channel-report.md): tin.computer's homepage form, the guards
  on it, and the run that builds each lead's report page and emails it.
- [Connection requests](linkedin-requests.md): LinkedIn requests to the people who fit and the
  people a member chooses, sent one at a time from the member's session; the member's LinkedIn
  reads then read who accepted.
- [Client messages in Slack](slack-client-messages.md): the daily post in a client's
  notifications channel, and the new lead, reply and booked call posts in their main channel.
- [Accepted requests in Slack](linkedin-accepts.md): a post in the client's notifications
  channel when someone accepts, with the campaign and what Tin sends next.
- [People who engaged with your LinkedIn posts](linkedin-engagers.md): the founder's posts,
  who reacted, their ICP ratings and the list in Files.
- [People who viewed your LinkedIn profile](linkedin-profile-viewers.md): the profile-views
  list read daily, each viewer in People, scored, and asked to connect when they fit.
- [Export your LinkedIn connections](linkedin-connections.md): first-degree connections with
  their current company and position, in the columns of LinkedIn's Connections.csv.
- [Save your LinkedIn feed](linkedin-feed.md): the home feed's posts daily, with new posts' first
  comments and reactors, as JSON in Files for content work.
- [LinkedIn messages to people you name](linkedin-messages.md): one message to each named
  connection, with their first name, one at a time from the member's session in their hours.
- [Read your LinkedIn inbox](linkedin-inbox.md): recent inbox conversations and messages (last 14
  days by default) in Postgres, project Files and the `read_linkedin_inbox` MCP tool.
- [Project API connections](project-api-connections.md): secure credentials and external requests.
- [Stripe and PostHog connections](stripe-and-posthog-connections.md): the first-party read-only
  connections, their operations, projected records and offline test fakes.
- [Run summaries and Slack](run-summaries.md): the short summary a supported workflow keeps on
  each run, and posting it to the Slack channels a saved workflow names.
- [Request indexing](search-indexing.md): asking Google to index a project's pages through an
  operator's Search Console worker, with Tin's queue and receipts.
- [Bing Webmaster and Business Hub](console-worker.md): reading a project's Bing Webmaster Tools
  site and ChatGPT Business Hub listing, and submitting pages to Bing, through an operator's
  signed-in console worker.
- [Analytics (Agent Traffic)](agent-traffic-connection.md): the pilot connection to Agent
  Traffic's edge service, its card, the Analytics page, durable removals, workflow reads and
  MCP's report.
- [AI Visibility](ai-visibility.md): the weekly page of how often AI answer engines name and
  recommend a project, the workflow that measures it on a schedule, and the operator import;
  [writing a client's panel](ai-visibility-panel.md) with `organic.ai_visibility_panel`.
- [Agent Recs](agent-recs.md): the tab of where coding agents recommend a project, read from the
  project's agent-recs/ files, and how an agent changes it without a deploy.
- [Failed-payment recovery](payment-recovery.md): the Revenue system's first workflow, from
  Stripe's failed payments to approved emails sent from the founder's Gmail.
- [Paid ads assessment](paid-ads-assessment-implementation.md): the native LLM flow that decides
  whether Google Search ads fit, its evidence sources, scorer and outputs.
- [Google Ads launch and monitor](paid-ads-launch-implementation.md): the identifier-entry
  Google Ads connection, the approval-gated launch of one Search campaign and the daily monitor
  with its automatic changes and approval-gated proposals.
- [Content programs](content-program-implementation.md), [draft generation](content-generation-implementation.md),
  [review and revisions](content-review.md) and [repository-aware delivery](repository-aware-content-delivery.md).
- [One content.generate](one-content-generate.md): typed plan items, and how articles, answer
  pages and page refreshes are drafted, reviewed and delivered.
- [website.change](website-change.md): approved changes to a founder's site (pages, and the
  technical fixes the latest audit found); its two modes, recorded approvals, protected paths
  and the change-row contract.
- [Writing style capture](writing-style-capture.md) and [editorial judgment](content-editorial-judgment.md).
- [Brand and design capture](brand-capture.md) and [reviewed document pairs](reviewed-project-documents.md).
- [Organic system execution](organic-system-execution.md) and [content continuation](organic-content-continuation.md).
- [AI answers through DataForSEO](ai-answers-dataforseo.md): what each answer engine measures,
  vendor prices and how the organic audit calls it.
- [Refreshing existing pages](content-refresh.md): the weekly page refresh and its exact source patch.
- [Technical repair](technical-fix.md): site-fix-v5, the rules website.change applies to the latest audit.
- [Diagram renderer](diagram-renderer.md), [composition checks](diagram-composition-quality.md)
  and [creative Studio](creative-studio.md).
- [Agent file uploads](agent-file-uploads.md): how a member's coding agent puts images, videos
  and text files it made into project Files through a short-lived link, since MCP carries no
  file bytes.
- [Feature films](feature-films.md): short captioned videos of a feature for LinkedIn and X, made
  by a founder's coding agent with Tin's film kit and kept by Tin for the founder to decide on, or
  filmed from Tin's own dashboard on a demo world, frame by frame.

Keep public examples synthetic. Do not add customer files, run receipts, credentials,
private screenshots or licensed font binaries to documentation or fixtures.
