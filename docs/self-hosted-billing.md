# Optional billing for self-hosted Tin

Tin uses one engine and migration history. Customer payments are a deployment capability,
not a requirement for workflows, project files, MCP, or usage observations.

## Self-hosted default

`TIN_LITE_BILLING_ENABLED=false` is the default. No Stripe secrets are required. The runtime
does not attach prepaid admission/settlement, start payment reconciliation, register payment
HTTP routes/webhooks or expose billing MCP tools. The dashboard does not request billing state,
offer payment navigation or process stale Checkout-return parameters. Ordinary run usage remains
available. Billing tables remain empty in the shared migration chain.

Operators supply their own infrastructure and supported provider access; disabling customer
payments does not remove provider costs or other deployment prerequisites. Native model-service
usage and Codex API usage have separate trusted accounting contracts. API-enabled Codex runs
use the server-held `TIN_LITE_LUNA_API_KEY` through a protected relay; historical OAuth runs
retain their pinned authentication. Self-host operators can select API execution using
`TIN_LITE_CODEX_API_PROJECTS` and the required runtime images without enabling customer billing.
An entirely fresh no-OAuth deployment has not yet passed clean-clone acceptance; see
[self-hosting limits](feature-status.md#source-release-and-self-hosting-limits). Existing workflow resource bounds,
provider spending ceilings, fencing, permissions, review and overlap rules still apply. This
change does not add a new general self-hosted concurrency/operational-budget administration UI.

## Hosted deployment

Set `TIN_LITE_BILLING_ENABLED=true` to attach the billing service and expose its APIs/tools.
`TIN_LITE_BILLING_TEST_ENABLED=true` separately starts paid work and top-ups; despite its name
it is the paid-work switch in either Stripe mode. `TIN_LITE_STRIPE_MODE` (`test` by default, or
`live`) picks the Stripe mode, and startup refuses a `STRIPE_SECRET_KEY` from the other mode.
Supply that mode's secret key and webhook signing secret. Credentials alone do not enroll
workspaces or enable billing. See [switching to live mode](prepaid-billing-implementation.md#switching-to-live-mode).

Hosted Tin also enables `TIN_LITE_BILLING_HOSTED_DEFAULTS_ENABLED=true` together with welcome
credits. On authenticated project discovery this enables run billing for workspaces with
established ownership and creates missing policies of $25 per run, $100 a month and $50 per
scheduled run (`HOSTED_DEFAULT_*` in `billing.py`). Existing ownership, balances and limits are
preserved. New paid schedules still
need explicit standing spending authority. Supported new Codex executions use API runners
without a per-project API allowlist; private workflow execution keeps its separate pilot gate.
Without hosted defaults, enrollment remains an explicit operator action.

These defaults are [deployed and accepted](studio-api-and-hosted-credits.md), including Studio
model and voice costs. Self-host defaults remain off. Starts use configured conservative
estimates and internal per-provider-call funding, not mandatory quote approval or a whole-run
hold. Only verified actual usage is charged; see [coverage](workflow-billing-coverage.md).
Both Start here workflows and their approved initial setup children remain included.

To pause new paid work, keep billing enabled and set the test flag false. Reads and reconciliation
remain available; existing payment and reservation records are not discarded. Startup rejects
`BILLING_ENABLED=false` against a database containing enrolled billing accounts, rather than
silently treating funded projects as unbilled. No automatic account conversion or data deletion
is performed. Before upgrading an existing billed deployment, explicitly set the new flag true.

Live mode charges supplier list prices at cost: published OpenAI, data-provider and fal rates,
no markup or execution fee, and Tin pays for sandbox time. The illustrative fallback card
(`tin-test-only-v1`) is refused in live mode, so a profile priced only by it cannot start.
The existing billing eligibility limits and accounting acceptance requirements still apply.

## Welcome credits

Hosted deployments can enable `TIN_LITE_BILLING_WELCOME_CREDITS_ENABLED=true` to grant
each authenticated Tin user $10 once. The grant goes into their first joined workspace's
shared balance after project setup. It is not per login, project or workspace. Existing
Tin users receive the same grant via `scripts/grant_welcome_credits.py --apply`; without
`--apply` the script only counts users awaiting a grant. It never imports the shared Clerk
directory. Users without a project receive their grant when they join or create one.

Migration 035 separates a credit wallet from paid-run enrollment. A welcome grant alone does
not enroll the wallet; hosted defaults perform enrollment separately as described above.
Deployments without that switch may still hold welcome-only wallets. Project limits and
start-time balance checks remain authoritative; old quotes retain their historical meaning.
Workspace creators (or the sole existing workspace administrator for legacy ownerless
workspaces) administer new wallets;
joining users never gain workspace membership or billing authority from a grant.

The append-only ledger records `welcome_credit`, not a paid Stripe top-up or invoice.
Welcome credits are spent before paid funds. They do not become refundable deposits.
Refunds are handled by support through Stripe, with no dashboard, HTTP or MCP refund action.
Existing payment/webhook reconciliation and financial history remain intact.

## Promotional credits

Promotional credits, such as a hackathon's $300, post a `promo_credit` ledger row (migration
112). Like welcome credits they go to a workspace the person bills to, are spent before paid
funds and never become refundable. A workspace someone else bills to never receives them.

People claim them from a sign-up link, `https://app.tin.computer/sign-up?promo=<slug>`. The
dashboard keeps the `promo` value through Clerk's sign-up and posts it to `POST
/api/promo-claims` once the person has a project. An operator opens the campaign first:

```
tin-lite promo-campaign --slug rlc-hacks --name "RLC Hacks" --amount-usd 300 \
  --max-claims 120 --gate list --confirmed --closes 2027-01-31T23:59:00+00:00
tin-lite promo-participants --slug rlc-hacks --file participants.csv
tin-lite promo-claims --slug rlc-hacks
tin-lite promo-decide --slug rlc-hacks --email person@example.com approve
```

`promo-campaign` changes only the fields given once a campaign exists. A claim is granted at
once when its gate passes, and held with a reason otherwise:

- `sponsorship_pending` until the campaign is `--confirmed`;
- `not_on_list` for a `--gate list` campaign when none of the person's verified Clerk emails
  is on the organizer's list (`promo-participants` reads every address in any file);
- `over_cap` once the campaign has granted `--max-claims`;
- `no_workspace` until the person has a workspace they bill to; their next sign-in retries.

Every change to a campaign or its list grants the held claims that now pass. `promo-decide
approve` grants one past the list and cap (not before the sponsorship is confirmed), and
`refuse` keeps it from being granted. Each person claims a campaign once; the ledger's event
key comes from the campaign and the Clerk user. Claims outside `--opens`/`--closes` are
refused, but a claim made in time is still granted after the campaign closes. Tin keeps the
participant list as SHA-256 digests of lowercased emails, never the addresses. Grants send
`promo_credit_claimed` and `promo_credit_granted` to product analytics.

For a one-off grant without a campaign, `tin-lite grant-credits --email <e> --amount-usd 300
--reference <text>` grants once per reference. The two don't know about each other: don't use
both for the same person and promotion.
