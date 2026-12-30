"""Shared prepaid admission and settlement, separate from provider expense."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import asyncpg

from tin_lite.billing_contracts import (
    NANOS_PER_DOLLAR,
    BillingError,
    ProjectSpendingPolicy,
    digest,
    final_charge,
    object_value,
    receipt_charge,
    test_terms,
    usd,
)
from tin_lite.codex_api import api_enabled as codex_api_enabled
from tin_lite.workflow_costs import (
    BOUND_POLICY,
    admitted_amount,
    configured_terms,
    incremental,
    liability,
    session_funded,
)
from tin_lite.workflow_definitions import resolve_execution_contract
from tin_lite.workflow_inputs import normalize_workflow_inputs


async def configure_billing(database, settings):
    """Choose the payment policy once; observations do not depend on this service.

    Refuse to silently turn an enrolled hosted database into unbilled execution.
    Pausing paid work uses billing_test_enabled, while keeping reconciliation alive.
    Fresh self-hosted databases use the same migrations with empty billing tables.
    """
    if getattr(settings, "billing_enabled", False):
        database.billing = BillingService(database=database, settings=settings)
        return
    if await database.pool.fetchval("SELECT EXISTS (SELECT 1 FROM billing_accounts)"):
        raise RuntimeError(
            "This database contains billing accounts. Set TIN_LITE_BILLING_ENABLED=true; "
            "pause paid work with TIN_LITE_BILLING_TEST_ENABLED=false instead."
        )
    database.billing = None


# These workflows have no Tin charge. Collection compute is Tin-funded; X API
# credits are paid by the configured app's operator, and Zernio's per-account fee for
# LinkedIn by Tin, which covers reading LinkedIn results too. Supplier observations remain
# separate from the customer model ledger. Other entries buy no provider work.
CONNECTED_ACCOUNT_EXECUTORS = {
    "connections.collect": "tin-funded-connections-v1",
    # Tin pays the AI Visibility panel: DataForSEO answers, four model engines and the judge.
    "organic.ai_visibility": "tin-funded-ai-visibility-v1",
    "outreach.email_campaign": "tin-connected-email-v1",
    "outreach.awesome_submit": "tin-connected-github-v1",
    "social.x_publish": "tin-x-operator-funded-v1",
    "social.linkedin_publish": "tin-linkedin-operator-funded-v1",
    "social.linkedin_listen": "tin-linkedin-operator-funded-v1",
    "social.linkedin_results": "tin-linkedin-operator-funded-v1",
    # Tin pays the LinkedIn sandbox reads and the small ICP scoring calls.
    "social.linkedin_engagers": "tin-funded-linkedin-engagers-v1",
    # Tin pays the LinkedIn sandbox reads of who viewed a profile and the same ICP scoring.
    "social.linkedin_profile_viewers": "tin-funded-linkedin-profile-viewers-v1",
    # Tin pays the LinkedIn sandbox reads of a member's own connections and their positions.
    "social.linkedin_connections": "tin-funded-linkedin-connections-v1",
    # Tin pays the LinkedIn sandbox reads of a member's home feed and its posts' comments.
    "social.linkedin_feed": "tin-funded-linkedin-feed-v1",
    # Tin pays the LinkedIn sandbox reads of a member's inbox conversations and recent messages.
    "social.linkedin_inbox": "tin-funded-linkedin-inbox-v1",
    # Tin pays the LinkedIn sandbox calls that send approved requests and read who accepted.
    "social.linkedin_requests": "tin-funded-linkedin-requests-v1",
    # Tin pays a campaigns run: the LinkedIn sandbox calls that read accepts and replies and
    # send its messages, and the model calls that place leads, read replies and adapt words.
    # The requests themselves go out in the member's social.linkedin_requests run.
    "outreach.linkedin_campaign": "tin-funded-linkedin-campaign-v1",
    # Tin pays the LinkedIn sandbox calls that send a member's messages to people they name.
    "social.linkedin_messages": "tin-funded-linkedin-messages-v1",
    # Tin pays the PostHog reads and the ICP rating of each visitor RB2B posts, as for the
    # LinkedIn reads' rating.
    "people.rb2b_visitor": "tin-funded-rb2b-visitors-v1",
    # Tin pays the same ICP rating when it rates a project's earlier people in one go.
    "people.rate": "tin-funded-people-rate-v1",
    # Tin pays the one model call that turns a team call into Work items on its own board.
    "meetings.tasks": "tin-funded-meeting-tasks-v1",
    # Tin pays a Growth Channel Report for a homepage lead: Tin's own marketing, run on the
    # team project, never a founder's.
    "growth.channel_report": "tin-funded-growth-reports-v1",
    # Reading a project's own Attio lists into People buys no provider work and no model call.
    "people.crm_sync": "tin-connected-crm-sync-v1",
    # Adding a project's own leads to its HubSpot is the same: no paid provider, no model call.
    "people.hubspot_handover": "tin-connected-hubspot-handover-v1",
}
# Spending limits a new hosted project starts with, in nanodollars. Saved policies keep
# their own limits: these apply only where a project has no policy yet.
HOSTED_DEFAULT_PER_RUN_NANOS = 25_000_000_000
HOSTED_DEFAULT_MONTHLY_NANOS = 100_000_000_000
HOSTED_DEFAULT_SCHEDULE_MAX_NANOS = 50_000_000_000
# The largest promotional grant the operator CLI makes without --allow-large.
PROMO_CREDIT_LIMIT_NANOS = 1000 * NANOS_PER_DOLLAR
# A person's projects that still lack their workspace's enabled account or their own policy:
# what ensure_hosted_project would write. A workspace without a billing admin stays here.
HOSTED_PENDING = """FROM project_memberships m
    JOIN projects p ON p.id=m.project_id AND p.deleted_at IS NULL
    LEFT JOIN billing_accounts a ON a.workspace_id=p.workspace_id
    LEFT JOIN billing_project_policies pol ON pol.project_id=p.id
    WHERE m.clerk_user_id=$1
      AND (a.workspace_id IS NULL OR NOT a.run_billing_enabled OR pol.project_id IS NULL)"""
# Whether each signed-in step has work: the welcome credit, hosted defaults, held promo claims.
SIGNED_IN_BILLING_STATE = f"""EXISTS (SELECT 1 FROM billing_welcome_grants
        WHERE clerk_user_id=$1) AS credited,
    EXISTS (SELECT 1 {HOSTED_PENDING}) AS hosted_pending,
    EXISTS (SELECT 1 FROM promo_claims
        WHERE clerk_user_id=$1 AND state='held' AND reason='no_workspace') AS promo_held"""  # noqa: S608

LIMIT_HINT = " Raise the project's limits with set_project_spending_limits or on the Billing page."

# A billing_run_budgets row's liability() in SQL: committed usage, plus the execution fee
# once anything is committed, rounded up to cents and capped at the run's maximum.
_COMMITTED_LIABILITY_SQL = """LEAST(maximum_nanos,
    ((committed_nanos + CASE WHEN committed_nanos>0
      THEN (terms->>'execution_fee_nanos')::bigint ELSE 0 END
      + 9999999) / 10000000) * 10000000)"""
# A run that can do work now: it is pending or running, or it still holds its sandbox lease
# without waiting on its founder. Only these runs buy calls (begin_operation needs pending or
# running). A run waiting on its founder (needs_input, paused) buys none until a person
# acts, and one that has ended buys none once its lease is released, even before its bill
# settles.
_RUN_CAN_WORK_SQL = """(tree_run.status IN ('pending','running')
    OR (tree_run.lease_active AND tree_run.status NOT IN ('needs_input','paused')))"""
# A root budget (aliased b) with such a run anywhere in its tree. One fragment for the wallet's
# set-aside and the monthly limit, so they cannot drift apart.
_ROOT_CAN_WORK_SQL = f"""EXISTS (
        SELECT 1 FROM billing_run_budgets tree JOIN workflow_runs tree_run
          ON tree_run.id=tree.run_id
        WHERE tree.root_run_id=b.run_id AND {_RUN_CAN_WORK_SQL})"""  # noqa: S608 — static SQL, no caller text
# The admitted estimate of a per-call root that can buy work now ('reserved' and working).
# A root awaiting reconciliation ('pending'), one whose runs have ended, and one whose runs
# wait on the founder count at their committed liability alone; each later call is checked
# against the wallet again.
_UNSTARTED_ESTIMATE_SQL = f"""CASE WHEN b.status='reserved' AND {_ROOT_CAN_WORK_SQL}
    THEN COALESCE((b.terms->'estimate'->>'amount_nanos')::bigint, b.maximum_nanos)
    ELSE 0 END"""


def run_room(policy, usage, credits) -> int | None:
    """What one new root run may still spend: available credits, capped by the project's
    per-run limit and the rest of this month's limit. An invoiced wallet has no credit cap,
    so only its limits count; None when nothing caps the run."""
    caps = [] if credits["invoiced"] else [credits["available"]]
    if policy:
        caps += [policy["per_run_nanos"], policy["monthly_nanos"] - usage["exposure"]]
    # Postgres sums bigints into a Decimal, and terms are hashed and stored as JSON.
    return int(min(caps)) if caps else None


def cost_words(terms) -> str:
    """How a run's cost reads to the founder: its usual cost and its ceiling, kept apart, or
    the amount held up front when a session budget holds its whole ceiling."""
    maximum = terms["maximum_nanos"]
    estimate = terms.get("estimate", {}).get("amount_nanos", maximum)
    if estimate >= maximum:
        return f"This workflow can cost up to ${usd(maximum)}"
    if not incremental(terms):
        return (
            f"This workflow usually costs about ${usd(estimate)}, and it holds its "
            f"${usd(maximum)} maximum while it runs"
        )
    return f"This workflow usually costs about ${usd(estimate)}, never more than ${usd(maximum)}"


def project_limit_message(policy, amount, usage, *, terms=None) -> str | None:
    """Name the one project limit that blocks admission, or None when none does.

    `amount` is what admission checks (admitted_amount); `terms` words it for the founder.
    """
    if not policy:
        return "This project has no spending policy yet." + LIMIT_HINT
    words = cost_words(terms) if terms else f"This workflow can cost up to ${usd(amount)}"
    if amount > policy["per_run_nanos"]:
        return (
            f"{words}; the project's per-run limit is ${usd(policy['per_run_nanos'])}." + LIMIT_HINT
        )
    if usage["exposure"] + amount > policy["monthly_nanos"]:
        return (
            f"{words}, which would exceed this month's ${usd(policy['monthly_nanos'])} project "
            f"limit (${usd(usage['exposure'])} already committed)." + LIMIT_HINT
        )
    return None


class BillingService:
    def __init__(self, *, database, settings):
        self.db, self.settings = database, settings

    @property
    def mode(self):
        """The Stripe mode funding new credits; it labels new accounts, terms and views."""
        return getattr(self.settings, "stripe_mode", "test")

    def funds_notice(self, notice):
        return f"Test funds; {notice[0].lower()}{notice[1:]}" if self.mode == "test" else notice

    def fallback_terms(self, definition):
        # The fallback card's rates are invented, so they never charge live funds.
        if self.mode != "test":
            raise BillingError("unmetered_profile", "This execution profile is not billing-ready.")
        return test_terms(definition)

    async def workspace_billing_admin(self, conn, workspace_id):
        """One authority for wallet creation and activation, including older workspaces.

        An assigned billing admin wins; never replace one implicitly. Without an
        account, use the recorded creator, or the sole legacy workspace administrator.
        Project membership alone never confers billing authority.
        """
        return await conn.fetchval(
            """SELECT m.clerk_user_id FROM workspaces w
            LEFT JOIN billing_accounts a ON a.workspace_id=w.id
            JOIN workspace_memberships m ON m.workspace_id=w.id
              AND m.clerk_user_id=CASE
                WHEN a.workspace_id IS NOT NULL THEN a.admin_clerk_user_id
                WHEN w.created_by_clerk_user_id IS NOT NULL THEN w.created_by_clerk_user_id
                ELSE (SELECT min(legacy.clerk_user_id) FROM workspace_memberships legacy
                      WHERE legacy.workspace_id=w.id HAVING count(*)=1)
              END
            WHERE w.id=$1""",
            workspace_id,
        )

    async def ensure_hosted_project(self, conn, project_id):
        """Hosted policy only. Preserve existing ownership, credits and spending limits.

        The default includes standing schedule authority (HOSTED_DEFAULT_SCHEDULE_MAX_NANOS):
        credits are checked on every paid step and the monthly limit caps total spend. An admin can
        still clear it in Billing to keep paid scheduled runs off.
        """
        if not getattr(self.settings, "billing_hosted_defaults_enabled", False):
            return
        workspace_id = await conn.fetchval(
            "SELECT workspace_id FROM projects WHERE id=$1 AND deleted_at IS NULL",
            project_id,
        )
        admin = await self.workspace_billing_admin(conn, workspace_id)
        if admin is None:
            # Ambiguous or revoked authority must not become unbilled execution.
            return
        await conn.execute(
            """INSERT INTO billing_accounts(workspace_id, mode,
                admin_clerk_user_id, run_billing_enabled) VALUES($1,$3,$2,true)
            ON CONFLICT(workspace_id) DO UPDATE SET run_billing_enabled=true
            WHERE billing_accounts.workspace_id=$1 AND NOT billing_accounts.run_billing_enabled""",
            workspace_id,
            admin,
            self.mode,
        )
        # `concurrency` is no longer read: the money limits bound spending. The column is
        # written until a later migration drops it, so this release needs no migration.
        await conn.execute(
            """INSERT INTO billing_project_policies(project_id, workspace_id, per_run_nanos,
                monthly_nanos, concurrency, schedule_max_nanos, revision)
            VALUES($1,$2,$3,$4,1,$5,1)
            ON CONFLICT(project_id) DO NOTHING""",
            project_id,
            workspace_id,
            HOSTED_DEFAULT_PER_RUN_NANOS,
            HOSTED_DEFAULT_MONTHLY_NANOS,
            HOSTED_DEFAULT_SCHEDULE_MAX_NANOS,
        )

    async def ensure_hosted_projects(self, actor):
        if not getattr(self.settings, "billing_hosted_defaults_enabled", False):
            return
        # Every signed-in request reaches this. Once a person's projects have their account and
        # policy, one read answers it: the transaction below locks each workspace's billing
        # account, so a page's parallel requests would otherwise run one after another.
        pending = f"SELECT m.project_id {HOSTED_PENDING} ORDER BY p.workspace_id, p.id"
        if not await self.db.pool.fetch(pending, actor):
            return
        async with self.db.pool.acquire() as conn, conn.transaction():
            projects = await conn.fetch(pending, actor)
            for project in projects:
                await self.ensure_hosted_project(conn, project["project_id"])

    async def settle_signed_in(self, actor, state=None):
        """What a signed-in request owes billing, each step only when `state` says it has work.

        `state` holds SIGNED_IN_BILLING_STATE's columns; Database.record_tin_user reads them
        with its own in one query. Each step still checks again before it writes.
        """
        if state is None:
            state = await self.db.pool.fetchrow(f"SELECT {SIGNED_IN_BILLING_STATE}", actor)
        if not state["credited"]:
            await self.grant_welcome_credit(actor)
        if state["hosted_pending"]:
            await self.ensure_hosted_projects(actor)
        if state["promo_held"]:
            await self.retry_promo_claims(actor)

    async def grant_welcome_credit(self, actor):
        """One $10 grant per Tin user, pooled in their first joined workspace.

        Called after authenticated identity recording / project discovery, and by
        the bounded operator backfill. No Clerk directory import, payment, or
        billing enrollment. A user without a project is retried after provisioning.
        """
        if not getattr(self.settings, "billing_welcome_credits_enabled", False):
            return False
        # Normal authenticated reads need no user/account locks once credited.
        if await self.db.pool.fetchval(
            "SELECT true FROM billing_welcome_grants WHERE clerk_user_id=$1", actor
        ):
            return False
        async with self.db.pool.acquire() as conn, conn.transaction():
            # Same identity is serialized even across different workspaces/clients.
            user = await conn.fetchval(
                "SELECT clerk_user_id FROM tin_users WHERE clerk_user_id=$1 FOR UPDATE", actor
            )
            if not user or await conn.fetchval(
                "SELECT true FROM billing_welcome_grants WHERE clerk_user_id=$1", actor
            ):
                return False
            target = await conn.fetchrow(
                """SELECT p.id AS project_id, p.workspace_id
                   FROM project_memberships m JOIN projects p ON p.id=m.project_id
                   JOIN workspaces w ON w.id=p.workspace_id
                   WHERE m.clerk_user_id=$1
                   ORDER BY m.created_at, p.created_at, p.id LIMIT 1""",
                actor,
            )
            if target is None:
                return False
            account = await self.open_credit_wallet(conn, target["workspace_id"])
            # Ambiguous legacy workspaces need an explicitly assigned billing admin.
            # A joining member must never acquire that authority by claiming a grant.
            if account is None:
                return False
            amount, event_key = 10 * NANOS_PER_DOLLAR, f"welcome:{digest(actor)}"
            await self.post_ledger(
                conn,
                account=account,
                event_key=event_key,
                kind="welcome_credit",
                amount=amount,
                project_id=target["project_id"],
                reference="One-time welcome credit",
            )
            await conn.execute(
                """UPDATE billing_accounts SET welcome_remaining_nanos=welcome_remaining_nanos+$2
                   WHERE workspace_id=$1""",
                target["workspace_id"],
                amount,
            )
            await conn.execute(
                """INSERT INTO billing_welcome_grants(clerk_user_id, workspace_id, ledger_id,
                       amount_nanos) SELECT $1,$2,id,$3 FROM billing_ledger WHERE event_key=$4""",
                actor,
                target["workspace_id"],
                amount,
                event_key,
            )
            return True

    async def retry_promo_claims(self, actor):
        """Grant promotional claims that waited for this person's workspace (promo_claims.py)."""
        if not await self.db.pool.fetchval(
            """SELECT true FROM promo_claims
               WHERE clerk_user_id=$1 AND state='held' AND reason='no_workspace' LIMIT 1""",
            actor,
        ):
            return 0
        from tin_lite.promo_claims import PromoClaims

        return await PromoClaims(self).retry_held(actor)

    async def open_credit_wallet(self, conn, workspace_id):
        """The workspace's wallet, locked FOR UPDATE, opened if it has none yet.

        A wallet opened here holds credits without enrolling the workspace's runs in billing.
        Without a billing admin there is no wallet, and this returns None.
        """
        admin = await self.workspace_billing_admin(conn, workspace_id)
        if admin:
            await conn.execute(
                """INSERT INTO billing_accounts(workspace_id, mode, admin_clerk_user_id,
                       run_billing_enabled) VALUES($1,$3,$2,false)
                   ON CONFLICT(workspace_id) DO NOTHING""",
                workspace_id,
                admin,
                self.mode,
            )
        return await conn.fetchrow(
            "SELECT * FROM billing_accounts WHERE workspace_id=$1 FOR UPDATE", workspace_id
        )

    async def require_project(self, conn, project_id, actor):
        row = await conn.fetchrow(
            """SELECT p.* FROM projects p JOIN project_memberships m ON m.project_id=p.id
               WHERE p.id=$1 AND m.clerk_user_id=$2 AND p.deleted_at IS NULL""",
            project_id,
            actor,
        )
        if row is None:
            raise LookupError("project not found")
        return row

    async def require_admin(self, conn, workspace_id, actor, *, lock=False):
        account = await conn.fetchrow(
            """SELECT a.* FROM billing_accounts a
               WHERE a.workspace_id=$1 AND a.admin_clerk_user_id=$2
                 AND EXISTS (SELECT 1 FROM workspace_memberships m
                             WHERE m.workspace_id=a.workspace_id AND m.clerk_user_id=$2)""",
            workspace_id,
            actor,
        )
        if account is None:
            raise LookupError("billing account not found")
        if lock:
            account = await conn.fetchrow(
                "SELECT * FROM billing_accounts WHERE workspace_id=$1 FOR UPDATE", workspace_id
            )
        return account

    async def month_usage(self, conn, project_id):
        """This month's committed exposure of a project's root runs.

        Per-call funding reserves nothing at admission, so a run that can buy work now counts
        at the larger of its admitted estimate and its committed liability, as in
        wallet_credits. Otherwise any number of parallel starts pass before their first paid
        call and then fail mid-work. begin_operation keeps checking actual commitments for
        runs already admitted.
        """
        period = datetime.now(UTC).date().replace(day=1)
        return await conn.fetchrow(
            f"""SELECT COALESCE(sum(CASE WHEN status='settled'
                                        AND settled_at >= ($2::date::timestamp AT TIME ZONE 'UTC')
                                        THEN charged_nanos
                                      WHEN status<>'settled'
                                        AND terms->>'funding'='per_operation_v1'
                                        THEN GREATEST({_UNSTARTED_ESTIMATE_SQL},
                                                      {_COMMITTED_LIABILITY_SQL})
                                      WHEN status<>'settled' THEN maximum_nanos
                                      ELSE 0 END),0) AS exposure
               FROM billing_run_budgets b WHERE project_id=$1 AND run_id=root_run_id""",  # noqa: S608 — static SQL, no caller text
            project_id,
            period,
        )

    async def wallet_credits(self, conn, account):
        """The one definition of a wallet's held and available credits.

        The start check and the Billing page (get_project_spending) both read it, so a
        start is never refused with a figure the founder cannot see. reserved_nanos holds
        committed liabilities and whole session budgets. Per-call funding reserves nothing
        at admission, so the rest of the estimate of each per-call run that can buy work
        now is set aside too; otherwise parallel starts all pass before their first paid
        call and then fail mid-work.

        An invoiced wallet is billed outside Stripe: `invoiced` tells callers to skip the
        credit check, and its available figure may be negative.
        """
        estimates = await conn.fetchval(
            f"""SELECT COALESCE(sum(GREATEST(
                     {_UNSTARTED_ESTIMATE_SQL} - {_COMMITTED_LIABILITY_SQL}, 0)),0)
               FROM billing_run_budgets b WHERE b.workspace_id=$1 AND b.run_id=b.root_run_id
                 AND b.status='reserved' AND b.terms->>'funding'='per_operation_v1'""",  # noqa: S608 — static SQL, no caller text
            account["workspace_id"],
        )
        unreserved = account["balance_nanos"] - account["reserved_nanos"]
        # Only credits that exist can be set aside: balance = reserved + set aside + available.
        set_aside = min(estimates, max(unreserved, 0))
        return {
            "reserved": account["reserved_nanos"],
            "set_aside": set_aside,
            "available": unreserved - set_aside,
            "invoiced": account["funding"] == "invoiced",
        }

    async def schedule_affordable(self, conn, *, project_id, definition, inputs):
        """Whether a scheduled run of this definition would pass admission's credit and project
        limit checks now. A schedule paused because credits ran out resumes on this, so it reads
        the same figures `admit` does."""
        workspace_id = await conn.fetchval(
            "SELECT workspace_id FROM projects WHERE id=$1", project_id
        )
        account = await conn.fetchrow(
            "SELECT * FROM billing_accounts WHERE workspace_id=$1", workspace_id
        )
        if (
            account is None
            or not account["run_billing_enabled"]
            or account["status"] != "active"
            or not getattr(self.settings, "billing_test_enabled", False)
        ):
            return False
        policy = await conn.fetchrow(
            "SELECT * FROM billing_project_policies WHERE project_id=$1", project_id
        )
        usage = await self.month_usage(conn, project_id)
        credits = await self.wallet_credits(conn, account)
        try:
            terms = self.terms(
                definition, project_id, inputs, room=run_room(policy, usage, credits)
            )
        except BillingError:
            return False
        amount = admitted_amount(terms)
        return credits["available"] >= amount and not project_limit_message(
            policy, amount, usage, terms=terms
        )

    async def require_spending_actor(self, conn, run, project_id):
        actor = run["started_by_clerk_user_id"]
        if not actor and run["trigger_source"] == "schedule":
            actor = await conn.fetchval(
                """SELECT created_by_clerk_user_id FROM project_workflows
                   WHERE id=$1 AND project_id=$2 AND status='active'""",
                run["project_workflow_id"],
                project_id,
            )
        return await self.require_project(conn, project_id, actor)

    async def enroll_test(self, workspace_id, actor):
        """Explicit operator/pilot action, never implicit first-payer ownership."""
        if not getattr(self.settings, "billing_test_enabled", False):
            raise BillingError("billing_disabled", "Billing test mode is not enabled.")
        async with self.db.pool.acquire() as conn, conn.transaction():
            await conn.fetchval(
                "SELECT id FROM workspaces WHERE id=$1 FOR UPDATE",
                workspace_id,
            )
            if await self.workspace_billing_admin(conn, workspace_id) != actor:
                raise LookupError("billing administrator not found")
            existing = await conn.fetchrow(
                "SELECT * FROM billing_accounts WHERE workspace_id=$1", workspace_id
            )
            if existing and existing["admin_clerk_user_id"] != actor:
                raise BillingError("billing_admin_exists", "A billing admin is already assigned.")
            await conn.execute(
                """INSERT INTO billing_accounts(workspace_id, mode, admin_clerk_user_id)
                   VALUES($1,$3,$2) ON CONFLICT(workspace_id) DO UPDATE
                   SET run_billing_enabled=true WHERE billing_accounts.workspace_id=$1""",
                workspace_id,
                actor,
                self.mode,
            )
        return {"workspace_id": str(workspace_id), "mode": self.mode}

    async def set_funding(self, workspace_id, funding, *, reason, operator):
        """Operator CLI only: bill a managed client's workspace by invoice, or back to credits.

        Changes what later admissions and paid steps check; charges already in the ledger
        stay. A wallet returned to prepaid with a negative balance starts nothing paid until
        the balance is cleared.
        """
        if funding not in {"prepaid", "invoiced"}:
            raise BillingError("invalid_funding", "Funding is prepaid or invoiced.", 422)
        reason = (reason or "").strip()
        if not 0 < len(reason) <= 500:
            raise BillingError("invalid_reason", "Give a reason of at most 500 characters.", 422)
        async with self.db.pool.acquire() as conn, conn.transaction():
            account = await conn.fetchrow(
                "SELECT * FROM billing_accounts WHERE workspace_id=$1 FOR UPDATE", workspace_id
            )
            if account is None:
                raise LookupError("billing account not found")
            if account["funding"] == funding:
                return {"workspace_id": str(workspace_id), "funding": funding, "changed": False}
            await conn.execute(
                "UPDATE billing_accounts SET funding=$2 WHERE workspace_id=$1",
                workspace_id,
                funding,
            )
            await conn.execute(
                """INSERT INTO billing_funding_changes(id, workspace_id, funding, reason, operator)
                   VALUES($1,$2,$3,$4,$5)""",
                uuid4(),
                workspace_id,
                funding,
                reason,
                operator,
            )
        return {"workspace_id": str(workspace_id), "funding": funding, "changed": True}

    async def record_invoice_payment(self, workspace_id, amount_nanos, *, reference):
        """Operator CLI only: an invoice paid outside Stripe brings the balance back up.

        Idempotent per reference. Never more than the wallet's unpaid usage: this settles
        usage already charged and never grants credits.
        """
        reference = (reference or "").strip()
        if not 0 < len(reference) <= 200:
            raise BillingError(
                "invalid_reference", "Name the invoice in at most 200 characters.", 422
            )
        if type(amount_nanos) is not int or amount_nanos <= 0:
            raise BillingError("invalid_amount", "The payment must be a positive amount.", 422)
        async with self.db.pool.acquire() as conn, conn.transaction():
            account = await conn.fetchrow(
                "SELECT * FROM billing_accounts WHERE workspace_id=$1 FOR UPDATE", workspace_id
            )
            if account is None:
                raise LookupError("billing account not found")
            event_key = f"invoice_payment:{workspace_id}:{digest(reference)}"
            prior = await conn.fetchval(
                "SELECT amount_nanos FROM billing_ledger WHERE event_key=$1", event_key
            )
            if prior is None:
                if account["funding"] != "invoiced":
                    raise BillingError("not_invoiced", "This workspace is not billed by invoice.")
                used = max(-account["balance_nanos"], 0)
                if amount_nanos > used:
                    raise BillingError(
                        "overpayment",
                        f"This workspace has ${usd(used)} of unpaid usage; record at most that.",
                    )
            recorded = await self.post_ledger(
                conn,
                account=account,
                event_key=event_key,
                kind="adjustment",
                amount=amount_nanos,
                reference=f"Invoice paid: {reference}",
            )
            balance = await conn.fetchval(
                "SELECT balance_nanos FROM billing_accounts WHERE workspace_id=$1", workspace_id
            )
        return {
            "workspace_id": str(workspace_id),
            "recorded": recorded,
            "used_usd": usd(max(-balance, 0)),
        }

    async def promo_workspace(self, conn, clerk_user_id):
        """The workspace a person's promotional credits go to: one they bill to.

        The workspace that holds their welcome grant comes first, then one with a wallet,
        then the one they joined first. A workspace someone else bills to never receives them.
        """
        rows = await conn.fetch(
            """SELECT m.workspace_id FROM workspace_memberships m
               LEFT JOIN billing_welcome_grants g
                 ON g.workspace_id=m.workspace_id AND g.clerk_user_id=m.clerk_user_id
               LEFT JOIN billing_accounts a ON a.workspace_id=m.workspace_id
               WHERE m.clerk_user_id=$1
               ORDER BY g.clerk_user_id IS NULL, a.workspace_id IS NULL,
                        m.created_at, m.workspace_id""",
            clerk_user_id,
        )
        for row in rows:
            if await self.workspace_billing_admin(conn, row["workspace_id"]) == clerk_user_id:
                return row["workspace_id"]
        return None

    async def grant_promo_credit(
        self, clerk_user_id, amount_nanos, *, reference, allow_large=False
    ):
        """Operator CLI only: promotional credits for one Tin user, such as a hackathon's.

        Idempotent per reference: the ledger's unique event key allows one grant each, across
        every workspace. The credits go to a workspace the user bills to, opening its wallet
        as the welcome grant does when it has none. Like the welcome credit, they are spent
        before paid top-ups and never become refundable.
        """
        reference = (reference or "").strip()
        if not 0 < len(reference) <= 200:
            raise BillingError(
                "invalid_reference", "Name the grant in at most 200 characters.", 422
            )
        if type(amount_nanos) is not int or amount_nanos <= 0:
            raise BillingError("invalid_amount", "The grant must be a positive amount.", 422)
        if amount_nanos > PROMO_CREDIT_LIMIT_NANOS and not allow_large:
            raise BillingError(
                "large_grant",
                f"Grants above ${usd(PROMO_CREDIT_LIMIT_NANOS)} need --allow-large.",
                422,
            )
        event_key = f"promo_credit:{digest(reference)}"
        try:
            async with self.db.pool.acquire() as conn, conn.transaction():
                # The same lock grant_welcome_credit takes first, so the two never interleave.
                if not await conn.fetchval(
                    "SELECT clerk_user_id FROM tin_users WHERE clerk_user_id=$1 FOR UPDATE",
                    clerk_user_id,
                ):
                    raise LookupError("this person has never signed in to Tin")
                workspace_id, granted = await self.post_promo_credit(
                    conn, clerk_user_id, amount_nanos, event_key=event_key, reference=reference
                )
                if workspace_id is None:
                    raise LookupError("this person has no workspace they bill to")
                balance = await conn.fetchval(
                    "SELECT balance_nanos FROM billing_accounts WHERE workspace_id=$1",
                    workspace_id,
                )
        except asyncpg.UniqueViolationError:
            # Another grant with this reference committed first; this one wrote nothing.
            raise BillingError(
                "ledger_conflict", "This reference was granted at the same moment elsewhere."
            ) from None
        return {
            "workspace_id": str(workspace_id),
            "granted": granted,
            "balance_usd": usd(balance),
        }

    async def post_promo_credit(self, conn, clerk_user_id, amount_nanos, *, event_key, reference):
        """Post one promo_credit for a person; the caller holds their tin_users row FOR UPDATE.

        Returns (workspace_id, granted): granted is False when this event key was already
        posted for the same person and amount, and workspace_id is None when the person has
        no workspace they bill to yet (nothing is written then). Other terms raise
        ledger_conflict.
        """
        prior = await conn.fetchrow(
            "SELECT workspace_id, amount_nanos FROM billing_ledger WHERE event_key=$1",
            event_key,
        )
        if prior is not None:
            if (
                prior["amount_nanos"] != amount_nanos
                or await self.workspace_billing_admin(conn, prior["workspace_id"]) != clerk_user_id
            ):
                raise BillingError(
                    "ledger_conflict", "This reference was granted with different terms."
                )
            return prior["workspace_id"], False
        workspace_id = await self.promo_workspace(conn, clerk_user_id)
        account = await self.open_credit_wallet(conn, workspace_id) if workspace_id else None
        if account is None:
            return None, False
        granted = await self.post_ledger(
            conn,
            account=account,
            event_key=event_key,
            kind="promo_credit",
            amount=amount_nanos,
            reference=f"Promotional credit: {reference}",
        )
        if granted:
            # Spent first and kept out of refunds, as welcome_remaining_nanos is.
            await conn.execute(
                """UPDATE billing_accounts
                   SET welcome_remaining_nanos=welcome_remaining_nanos+$2
                   WHERE workspace_id=$1""",
                workspace_id,
                amount_nanos,
            )
        return workspace_id, granted

    async def update_policy(self, project_id, actor, policy: ProjectSpendingPolicy):
        if not policy.per_run_nanos or not policy.monthly_nanos or policy.schedule_max_nanos == 0:
            raise BillingError("invalid_limits", "Spending limits must be positive.", 422)
        async with self.db.pool.acquire() as conn, conn.transaction():
            # Limits are a workspace wallet control: its billing admin sets them for every
            # live project in the workspace, as the Billing page lists them.
            workspace_id = await conn.fetchval(
                "SELECT workspace_id FROM projects WHERE id=$1 AND deleted_at IS NULL", project_id
            )
            if workspace_id is None:
                raise LookupError("project not found")
            await self.require_admin(conn, workspace_id, actor, lock=True)
            old = await conn.fetchrow(
                "SELECT * FROM billing_project_policies WHERE project_id=$1", project_id
            )
            if policy.expected_revision != (old["revision"] if old else 0):
                raise BillingError("stale_policy", "Limits changed. Review the latest values.")
            await conn.execute(
                """INSERT INTO billing_project_policies(project_id, workspace_id, per_run_nanos,
                       monthly_nanos, concurrency, schedule_max_nanos)
                   VALUES($1,$2,$3,$4,1,$5) ON CONFLICT(project_id) DO UPDATE
                   SET per_run_nanos=$3, monthly_nanos=$4, schedule_max_nanos=$5,
                       revision=billing_project_policies.revision+1, updated_at=now()
                   WHERE billing_project_policies.project_id=$1""",
                project_id,
                workspace_id,
                policy.per_run_nanos,
                policy.monthly_nanos,
                policy.schedule_max_nanos,
            )
        return {"revision": policy.expected_revision + 1}

    def terms(
        self,
        definition,
        project_id,
        inputs=None,
        *,
        session_budget=True,
        before_v5=False,
        room=None,
    ):
        terms = self._terms(
            definition,
            project_id,
            inputs,
            session_budget=session_budget,
            before_v5=before_v5,
            room=room,
        )
        return configured_terms(terms, definition, inputs)

    def _terms(self, definition, project_id, inputs=None, **options):
        """Priced terms labelled with the Stripe mode that funds them."""
        return {**self._priced_terms(definition, project_id, inputs, **options), "mode": self.mode}

    def _priced_terms(
        self,
        definition,
        project_id,
        inputs=None,
        *,
        session_budget=True,
        before_v5=False,
        room=None,
    ):
        from tin_lite.codex_api import supports_api_definition
        from tin_lite.free_workflows import onboarding_is_free
        from tin_lite.service_pricing import service_terms

        if definition.get("executor") == "workflow.code":
            from tin_lite.workflow_code import POLICY, validate_code_definition

            if validate_code_definition(definition).metered:
                from tin_lite.code_models import model_terms

                return model_terms(definition)
            return {
                "rate_card": POLICY,
                "kind": "included",
                "mode": self.mode,
                "currency": "USD",
                "maximum_nanos": 0,
                "definition_sha256": digest(definition),
            }
        if onboarding_is_free(definition):
            return {
                "rate_card": "tin-funded-onboarding-v1",
                "kind": "included",
                "mode": self.mode,
                "currency": "USD",
                "maximum_nanos": 0,
                "definition_sha256": digest(definition),
            }
        native = service_terms(definition, inputs=inputs)
        if native is not None:
            if native["kind"] == "parent":
                native["codex_api_children"] = codex_api_enabled(self.settings, project_id)
                if not native["codex_api_children"] and (
                    definition["executor"]
                    in {
                        "growth.onboarding",
                        "content.plan",
                        "intel.world",
                        "intel.daily",
                        "client.weekly_update",
                    }
                    or (inputs or {}).get("technical_fix")
                    or definition.get("organic_system_policy", {}).get("version")
                    in {
                        "organic-traffic-v2",
                        "organic-traffic-v3",
                        "organic-traffic-v4",
                        "organic-traffic-v5",
                        "organic-traffic-v6",
                        "organic-traffic-v7",
                        "organic-traffic-v8",
                    }
                ):
                    raise BillingError(
                        "unmetered_profile", "This system needs API-billed Codex execution enabled."
                    )
            return native
        if definition.get("executor") in CONNECTED_ACCOUNT_EXECUTORS:
            return {
                "rate_card": CONNECTED_ACCOUNT_EXECUTORS[definition["executor"]],
                "kind": "included",
                "mode": self.mode,
                "currency": "USD",
                "maximum_nanos": 0,
                "definition_sha256": digest(definition),
                **(
                    {"external_api_funding": "operator_x_credits"}
                    if definition["executor"] == "social.x_publish"
                    else {}
                ),
            }
        if supports_api_definition(definition) and codex_api_enabled(self.settings, project_id):
            from tin_lite.codex_api_pricing import api_terms

            return api_terms(
                definition, session_budget=session_budget, before_v5=before_v5, room=room
            )
        return self.fallback_terms(definition)

    async def quote(
        self,
        *,
        runtime,
        project_id,
        actor,
        workflow_id=None,
        inputs=None,
        project_workflow_id=None,
        _review_source_run_id=None,
        preview_only=False,
    ):
        async with self.db.pool.acquire() as conn:
            project = await self.require_project(conn, project_id, actor)
            account = await conn.fetchrow(
                "SELECT * FROM billing_accounts WHERE workspace_id=$1", project["workspace_id"]
            )
            if account and account["run_billing_enabled"]:
                room = run_room(
                    await conn.fetchrow(
                        "SELECT * FROM billing_project_policies WHERE project_id=$1", project_id
                    ),
                    await self.month_usage(conn, project_id),
                    await self.wallet_credits(conn, account),
                )
        if not account or not account["run_billing_enabled"]:
            return {"enabled": False, "mode": "disabled"}
        configured = None
        if _review_source_run_id is not None:
            source = await self.db.get_run(_review_source_run_id)
            if source is None or source.project_id != project_id:
                raise LookupError("review not found")
            # A revision belongs to its saved card, but is not a fresh occurrence of
            # today's (possibly edited or archived) configuration.
            workflow_id, inputs = source.workflow_id, source.input
            project_workflow_id = source.project_workflow_id
        elif project_workflow_id:
            configured = await self.db.get_project_workflow(project_workflow_id)
            if configured is None or configured.project_id != project_id:
                raise LookupError("saved workflow not found")
            workflow_id, inputs = configured.workflow_id, configured.inputs
        workflow = await self.db.get_workflow(workflow_id)
        if workflow is None or workflow.project_id not in {None, project_id}:
            raise LookupError("workflow not found")
        workflow = await resolve_execution_contract(
            storage=runtime.storage,
            workflow=workflow,
            project_id=project_id,
            revision=configured.definition_commit_sha if configured else None,
            input_schema=configured.input_schema if configured else None,
        )
        normalized = normalize_workflow_inputs(
            schema=workflow.definition["input_schema"], project_id=project_id, inputs=inputs
        )
        terms = self.terms(workflow.definition, project_id, normalized, room=room)
        if terms["kind"] == "included":
            return {
                "enabled": False,
                "mode": self.mode,
                "maximum_usd": "0.00",
                "estimated_usd": "0.00",
                "approval_required": False,
                "notice": (
                    "Onboarding is free. No credits are reserved or deducted."
                    if terms["rate_card"] == "tin-funded-onboarding-v1"
                    else "Code-only execution is included; no credits are reserved or deducted."
                    if terms["rate_card"] == "bounded-code-v1"
                    else "No Tin model or delivery fee; uses your connected mailbox."
                ),
            }
        preview = {
            "enabled": True,
            "mode": self.mode,
            "currency": "USD",
            "maximum_usd": usd(terms["maximum_nanos"]),
            "estimated_usd": usd(
                terms.get("estimate", {}).get("amount_nanos", terms["maximum_nanos"])
            ),
            "estimate": terms.get("estimate"),
            "approval_required": False,
            "rate_card": terms["rate_card"],
            "notice": f"{cost_words(terms)}. Only actual verified usage is charged.",
        }
        if preview_only:
            return preview
        quote_id, expires = uuid4(), datetime.now(UTC) + timedelta(minutes=10)
        async with self.db.pool.acquire() as conn, conn.transaction():
            await self.require_project(conn, project_id, actor)
            await conn.execute(
                """INSERT INTO billing_quotes(id, project_id, actor_clerk_user_id, workflow_id,
                   project_workflow_id, definition_revision, input_sha256, terms,
                   maximum_nanos, expires_at)
                   VALUES($1,$2,$3,$4,$5,$6,$7,$8::jsonb,$9,$10)""",
                quote_id,
                project_id,
                actor,
                workflow.id,
                project_workflow_id,
                workflow.current_commit_sha,
                digest(normalized),
                json.dumps(terms),
                terms["maximum_nanos"],
                expires,
            )
        return {
            **preview,
            "id": str(quote_id),
            "mode": self.mode,
            "currency": "USD",
            "maximum_usd": usd(terms["maximum_nanos"]),
            "expires_at": expires.isoformat(),
            "rate_card": terms["rate_card"],
            "terms": terms,
            "notice": self.funds_notice(
                "Published OpenAI API rates, no markup or sandbox fee. "
                "Only verified usage is charged, up to this maximum."
                if terms["kind"] == "codex_api"
                else "Verified model and data-provider usage at the quoted rates. "
                "Child steps share this maximum; no orchestration fee."
                if "service_pricing" in terms
                else "Illustrative rates; no real customer charge."
            ),
        }

    async def admit(self, conn, *, run, definition, quote_id=None, parent_id=None):
        """Runs inside Database.create_run's transaction, including all alternate start paths."""
        if await self.admit_included(conn, run=run, definition=definition, parent_id=parent_id):
            if quote_id:
                raise BillingError("stale_quote", "This included workflow needs no paid quote.")
            return
        project = await conn.fetchrow(
            "SELECT workspace_id FROM projects WHERE id=$1", run["project_id"]
        )
        await self.ensure_hosted_project(conn, run["project_id"])
        account = await conn.fetchrow(
            "SELECT * FROM billing_accounts WHERE workspace_id=$1 FOR UPDATE",
            project["workspace_id"],
        )
        if not account or not account["run_billing_enabled"]:
            if definition.get("executor") == "workflow.code" or getattr(
                self.settings, "billing_hosted_defaults_enabled", False
            ):
                # Included code was admitted above. Hosted managed model calls must
                # not fall through to legacy unenrolled, unbilled execution.
                raise BillingError(
                    "billing_not_enrolled",
                    "Workflow billing needs an administrator to complete setup. "
                    "Your credits are unchanged; contact support.",
                )
            if quote_id:
                raise BillingError(
                    "billing_not_enrolled", "Billing is not enabled for this workspace."
                )
            return
        if definition.get("executor") in CONNECTED_ACCOUNT_EXECUTORS:
            if quote_id:
                raise BillingError("stale_quote", "This workflow does not need a paid quote.")
            return
        if (
            not getattr(self.settings, "billing_test_enabled", False)
            or account["status"] != "active"
        ):
            raise BillingError("billing_paused", "New paid runs are paused.")
        if parent_id:
            # Only trusted fixed-parent code passes this argument; it is never a client field.
            parent = await conn.fetchrow(
                """SELECT b.*, r.executor, r.status AS run_status FROM billing_run_budgets b
                   JOIN workflow_runs r ON r.id=b.run_id
                   WHERE b.run_id=$1 AND b.project_id=$2""",
                parent_id,
                run["project_id"],
            )
            if parent is None:
                historical = await conn.fetchrow(
                    """SELECT id AS run_id, executor, status AS run_status
                       FROM workflow_runs WHERE id=$1 AND project_id=$2""",
                    parent_id,
                    run["project_id"],
                )
                if (
                    historical
                    and historical["run_status"] in {"pending", "running"}
                    and await self.valid_child(conn, historical, run, definition)
                ):
                    # A pre-enrollment parent must not acquire retroactive liability.
                    return
            if (
                not parent
                or parent["run_status"] not in {"running", "pending"}
                or parent["status"] != "reserved"
                or not await self.valid_child(conn, parent, run, definition)
            ):
                raise BillingError(
                    "invalid_child_budget", "The parent spending allocation is unavailable."
                )
            parent_terms = object_value(parent["terms"])
            root = await conn.fetchrow(
                "SELECT status FROM billing_run_budgets WHERE run_id=$1", parent["root_run_id"]
            )
            if root["status"] != "reserved":
                raise BillingError("invalid_child_budget", "The parent budget is no longer active.")
            profile = definition.get("procedure", {}).get("sandbox", {}).get("profile", "default")
            if definition.get("executor") == "codex.procedure" and profile in {
                "default",
                "isolated",
            }:
                from tin_lite.codex_api_pricing import api_terms

                if parent_terms.get("codex_api_children"):
                    # A procedure that fans out to subagents runs them only when the
                    # credits, the project's limits and the parent's budget can hold their
                    # reservations at once; otherwise it works one request at a time.
                    root_budget = await conn.fetchrow(
                        "SELECT maximum_nanos, committed_nanos FROM billing_run_budgets "
                        "WHERE run_id=$1",
                        parent["root_run_id"],
                    )
                    room = run_room(
                        await conn.fetchrow(
                            "SELECT * FROM billing_project_policies WHERE project_id=$1",
                            run["project_id"],
                        ),
                        await self.month_usage(conn, run["project_id"]),
                        await self.wallet_credits(conn, account),
                    )
                    remaining = root_budget["maximum_nanos"] - root_budget["committed_nanos"]
                    spend_room = remaining if room is None else min(room, remaining)
                    terms = api_terms(definition, child=True, spend_room=spend_room)
                else:
                    terms = self.fallback_terms(definition)
                terms = {**terms, "mode": self.mode}
            else:
                terms = self.terms(definition, run["project_id"], object_value(run["input"]))
            if "service_pricing" in terms:
                terms["service_pricing"] = parent_terms["service_pricing"]
            if incremental(parent_terms):
                terms = configured_terms(terms, definition, object_value(run["input"]))
            else:
                terms.pop("funding", None)
                terms.pop("estimate", None)
            if terms["kind"] == "parent":
                terms["codex_api_children"] = parent_terms.get("codex_api_children", False)
            await self._insert_budget(
                conn,
                run,
                parent["workspace_id"],
                parent["root_run_id"],
                terms,
                parent["maximum_nanos"],
                None,
                parent["period_start"],
            )
            return
        policy = await conn.fetchrow(
            "SELECT * FROM billing_project_policies WHERE project_id=$1", run["project_id"]
        )
        usage = await self.month_usage(conn, run["project_id"])
        credits = await self.wallet_credits(conn, account)
        room = run_room(policy, usage, credits)
        terms = self.terms(definition, run["project_id"], object_value(run["input"]), room=room)
        if run["trigger_source"] == "schedule":
            await self.require_spending_actor(conn, run, run["project_id"])
            # Standing monetary authority belongs to an explicitly configured policy.
            if not policy or (policy["schedule_max_nanos"] or 0) < terms["maximum_nanos"]:
                raise BillingError(
                    "schedule_not_funded",
                    "This schedule has no sufficient standing spending limit.",
                )
        else:
            await self.require_project(conn, run["project_id"], run["started_by_clerk_user_id"])
            quote = (
                await conn.fetchrow("SELECT * FROM billing_quotes WHERE id=$1", quote_id)
                if quote_id
                else None
            )
            if quote_id and not quote:
                raise BillingError(
                    "stale_quote", "This quote is unavailable. Start again without a quote.", 402
                )
            quoted_terms = object_value(quote["terms"]) if quote else None
            if quoted_terms and quoted_terms.get("kind") == "codex_api":
                # A quote pinned its ceiling from the room it saw; the limit and credit checks
                # below still hold the run to today's room.
                terms = self.terms(
                    definition,
                    run["project_id"],
                    object_value(run["input"]),
                    room=quoted_terms["maximum_nanos"],
                )
            # A still-valid pre-session quote keeps its original runtime and funding.
            if quoted_terms and session_funded(terms) and not session_funded(quoted_terms):
                terms = self.terms(
                    definition,
                    run["project_id"],
                    object_value(run["input"]),
                    session_budget=False,
                    before_v5=True,
                )
            # A still-valid quote issued before v5 keeps its v3/v4 contract and $5 ceiling.
            elif quoted_terms and quoted_terms.get("kind") == "codex_api" and quoted_terms != terms:
                previous = self.terms(
                    definition,
                    run["project_id"],
                    object_value(run["input"]),
                    session_budget=session_funded(quoted_terms),
                    before_v5=True,
                )
                if quoted_terms == previous:
                    terms = previous
            # A still-valid quote issued before isolated procedures joined v3 keeps v1.
            from tin_lite.codex_api_pricing import isolated_v1_terms, issued_before_isolated_v3

            if quoted_terms and issued_before_isolated_v3(quoted_terms, terms, definition):
                terms = configured_terms(
                    isolated_v1_terms(
                        self._terms(
                            definition,
                            run["project_id"],
                            object_value(run["input"]),
                            session_budget=False,
                            before_v5=True,
                        )
                    ),
                    definition,
                    object_value(run["input"]),
                )
            # Previously issued quotes preserve their whole-run funding contract.
            if quoted_terms and "funding" not in quoted_terms:
                expected = {k: v for k, v in terms.items() if k not in {"funding", "estimate"}}
            # A quote issued before calibrated estimates keeps its estimate at the ceiling.
            elif quoted_terms and quoted_terms.get("estimate", {}).get("policy") == BOUND_POLICY:
                expected = configured_terms(
                    terms, definition, object_value(run["input"]), policy=BOUND_POLICY
                )
            else:
                expected = terms
            if quote and (
                quote["project_id"] != run["project_id"]
                or quote["actor_clerk_user_id"] != run["started_by_clerk_user_id"]
                or quote["workflow_id"] != run["workflow_id"]
                or quote["project_workflow_id"] != run["project_workflow_id"]
                or quote["definition_revision"] != run["definition_commit_sha"]
                or quote["input_sha256"] != digest(object_value(run["input"]))
                or quoted_terms != expected
                or quote["expires_at"] <= datetime.now(UTC)
            ):
                raise BillingError(
                    "stale_quote", "This quote changed or expired. Request a new quote."
                )
            if await conn.fetchval(
                "SELECT run_id FROM billing_run_budgets WHERE quote_id=$1", quote_id
            ):
                raise BillingError(
                    "quote_used", "This quote already belongs to a run. Retry its original request."
                )
            if quoted_terms:
                terms = quoted_terms
        maximum = terms["maximum_nanos"]
        # Admission checks the estimate; the ceiling stays each paid call's hard stop.
        amount = admitted_amount(terms)
        period = datetime.now(UTC).date().replace(day=1)
        if limit := project_limit_message(policy, amount, usage, terms=terms):
            raise BillingError("project_limit", limit, 402)
        if not credits["invoiced"] and credits["available"] < amount:
            set_aside = credits["set_aside"]
            raise BillingError(
                "insufficient_funds",
                f"{cost_words(terms)}. "
                f"Available credits: ${usd(max(credits['available'], 0))}"
                + (f" after ${usd(set_aside)} set aside for runs in progress" if set_aside else "")
                + ". Add credits before starting.",
                402,
            )
        await conn.execute(
            "UPDATE billing_accounts SET reserved_nanos=reserved_nanos+$2 WHERE workspace_id=$1",
            account["workspace_id"],
            liability(terms, 0),
        )
        await self._insert_budget(
            conn, run, account["workspace_id"], run["id"], terms, maximum, quote_id, period
        )

    async def admit_included(self, conn, *, run, definition, parent_id):
        from tin_lite.free_workflows import (
            OPERATION,
            included_execution,
            onboarding_is_free,
            receipt_key,
        )

        parent_included = None
        if parent_id:
            parent_included = await included_execution(self.db, parent_id, conn=conn)
            if parent_included:
                parent = await conn.fetchrow(
                    """SELECT id AS run_id, executor, status AS run_status
                       FROM workflow_runs WHERE id=$1 AND project_id=$2""",
                    parent_id,
                    run["project_id"],
                )
                if (
                    not parent
                    or parent["run_status"] not in {"pending", "running"}
                    or not await self.valid_child(conn, parent, run, definition)
                ):
                    raise BillingError(
                        "invalid_child_budget", "The free setup step is unavailable."
                    )
        code_only = definition.get("executor") == "workflow.code"
        if code_only:
            from tin_lite.workflow_code import validate_code_definition

            code_only = not validate_code_definition(definition).metered
        if not parent_included and not code_only and not onboarding_is_free(definition):
            return False
        await self.require_spending_actor(conn, run, run["project_id"])
        api_enabled = (
            parent_included["codex_api"]
            if parent_included
            else codex_api_enabled(self.settings, run["project_id"])
        )
        api_terms = None
        from tin_lite.codex_api import supports_api_definition

        if api_enabled and supports_api_definition(definition):
            from tin_lite.codex_api_pricing import api_terms as priced_api_terms

            api_terms = priced_api_terms(definition)
        key = receipt_key(run["id"])
        await self.db.start_effect(conn, execution_key=key, operation=OPERATION)
        await self.db.complete_effect(
            conn,
            execution_key=key,
            result={
                "run_id": str(run["id"]),
                "project_id": str(run["project_id"]),
                # A billing parent dispatches its prepared child; recovery never starts it.
                "parent_run_id": str(parent_id) if parent_id else None,
                "root_run_id": parent_included["root_run_id"]
                if parent_included
                else str(run["id"]),
                "reason": "bounded-code-v1" if code_only else "onboarding",
                "codex_api": api_enabled if not code_only else False,
                "api_terms": api_terms,
            },
        )
        return True

    async def _insert_budget(
        self, conn, run, workspace_id, root_id, terms, maximum, quote_id, period
    ):
        await conn.execute(
            """INSERT INTO billing_run_budgets(run_id, root_run_id, workspace_id, project_id,
                 quote_id, terms, maximum_nanos, period_start)
                 VALUES($1,$2,$3,$4,$5,$6::jsonb,$7,$8)""",
            run["id"],
            root_id,
            workspace_id,
            run["project_id"],
            quote_id,
            json.dumps(terms),
            maximum,
            period,
        )

    async def valid_child(self, conn, parent, run, definition):
        """A budget edge follows the fixed recipe or the founder's pinned picks.

        A client-provided key/prefix alone cannot authorize a new paid child.
        Child admission is inside the parent's account-locked transaction.
        """
        key = run["start_idempotency_key"]
        parent_id = parent["run_id"]
        if parent["executor"] == "social.x_draft":
            from tin_lite.x_draft import STEPS

            step = next((s for s, child in STEPS.items() if child == definition["key"]), None)
            prepared = await self.db.get_effect(f"x-draft:{parent_id}:prepare", conn=conn)
            return bool(
                step
                and key == f"x-draft:{parent_id}:{step}"
                and prepared
                and prepared.status == "completed"
                and prepared.result["definitions"].get(step) == definition
                and str(run["definition_commit_sha"]) == prepared.result["definition_revision"]
            )
        if parent["executor"] == "organic.traffic_system":
            from tin_lite.organic_system import (
                MEASURE_STEPS,
                REFRESH_KEY,
                STEPS,
                measures_pages,
                runs_recipe,
            )

            if definition["key"] in MEASURE_STEPS.values():
                # v7's weekly snapshot and Page decisions, pinned at preparation like its steps.
                step = next(s for s, child in MEASURE_STEPS.items() if child == definition["key"])
                prepared = await self.db.get_effect(f"traffic:{parent_id}:prepare", conn=conn)
                return bool(
                    key == f"system:{parent_id}:{step}"
                    and prepared
                    and prepared.status == "completed"
                    and measures_pages(prepared.result.get("policy"))
                    and prepared.result["definitions"].get(step) == definition
                )
            if definition["key"] == REFRESH_KEY:
                # The recipe's first page refresh, pinned at preparation like its steps.
                prepared = await self.db.get_effect(f"traffic:{parent_id}:prepare", conn=conn)
                return bool(
                    key == f"system:{parent_id}:refresh"
                    and prepared
                    and prepared.status == "completed"
                    and runs_recipe(prepared.result.get("policy"))
                    and prepared.result["definitions"].get("refresh") == definition
                )
            prepared = await self.db.get_effect(f"traffic:{parent_id}:prepare", conn=conn)
            policy = (prepared.result or {}).get("policy") if prepared else None
            if not runs_recipe(policy):
                return False
            # website.change is both the technical and the delivery step, so its step comes
            # from the start key and it must be the definition pinned for that step.
            pinned = prepared.status == "completed" and prepared.result.get("definitions", {})
            if definition["key"] == STEPS["delivery"]:
                step = key.removeprefix(f"system:{parent_id}:")
                return bool(
                    step in {"technical", "delivery"} and pinned and pinned.get(step) == definition
                )
            step = next((s for s, workflow in STEPS.items() if workflow == definition["key"]), None)
            if step == "draft" and (not pinned or pinned.get(step) != definition):
                return False
            return step is not None and key == f"system:{parent_id}:{step}"
        if parent["executor"] in {"intel.world", "intel.daily"}:
            # Daily intelligence's child is its judge, at the parent's own registry revision,
            # under a start key the parent derives from its run: the first attempt's, or the
            # one retry's after a temporary provider failure (intel_judge.retry_child).
            from tin_lite.intel_judge import PARENTS, start_keys

            revision = await conn.fetchval(
                "SELECT definition_commit_sha FROM workflow_runs WHERE id=$1", parent_id
            )
            return bool(
                PARENTS.get(definition.get("key")) == parent["executor"]
                and key in start_keys(parent_id)
                and revision is not None
                and str(run["definition_commit_sha"]) == str(revision)
            )
        if parent["executor"] == "client.weekly_update":
            # The weekly update's one child is its writer, at the parent's own registry
            # revision, under a start key the parent derives from its run (an attempt's).
            from tin_lite.weekly_update import WRITER_KEY
            from tin_lite.weekly_update_activities import start_keys as writer_keys

            revision = await conn.fetchval(
                "SELECT definition_commit_sha FROM workflow_runs WHERE id=$1", parent_id
            )
            return bool(
                definition.get("key") == WRITER_KEY
                and key in writer_keys(parent_id)
                and revision is not None
                and str(run["definition_commit_sha"]) == str(revision)
            )
        if parent["executor"] == "content.plan":
            # v9: the plan's one child is its planning agent, at the plan's own registry
            # revision, under the start key the plan derives from its run.
            from tin_lite.content_plan_agent import RESEARCH_KEY

            revision = await conn.fetchval(
                "SELECT definition_commit_sha FROM workflow_runs WHERE id=$1", parent_id
            )
            return bool(
                definition.get("key") == RESEARCH_KEY
                and key == f"content:{parent_id}:research"
                and revision is not None
                and str(run["definition_commit_sha"]) == str(revision)
            )
        if parent["executor"] != "growth.onboarding":
            return False
        if key == f"onboarding:{parent_id}:plan":
            return definition["key"] == "growth.onboarding_plan"
        from tin_lite.growth_onboarding import (
            chosen_systems,
            picked_actions,
            plan_block,
            plan_picks,
        )
        from tin_lite.growth_onboarding_activities import repaired_action_inputs

        approved = await self.db.get_effect(f"onboarding:{parent_id}:approved_plan", conn=conn)
        if not approved or approved.status != "completed" or not approved.result:
            return False
        text = approved.result["text"]
        picked, offered = plan_picks(text)
        actions = picked_actions(plan_block(text), chosen_systems(picked, offered))
        parent_input = None
        for index, action in enumerate(actions):
            suffix = ":first" if action["mode"] != "once" else ""
            if key != f"onboarding:{parent_id}:setup:{index}:{action['key']}{suffix}":
                continue
            if definition["key"] != action["key"]:
                return False
            if parent_input is None:
                parent_input = object_value(
                    await conn.fetchval("SELECT input FROM workflow_runs WHERE id=$1", parent_id)
                )
            # Setup repairs padded or out-of-set inputs before starting the child; admit the
            # same repaired inputs, or the free onboarding budget refuses its own children.
            repaired, _notes = repaired_action_inputs(
                action, definition["input_schema"], parent_input or {}
            )
            expected = normalize_workflow_inputs(
                schema=definition["input_schema"],
                project_id=run["project_id"],
                inputs=repaired,
            )
            return expected == object_value(run["input"])
        return False

    async def run_operation_exposure(self, conn, run_id):
        """Observed plus uncertain supplier usage for an incrementally funded run.

        Read-only runtime ceiling input, not spending authorization. Every dispatch
        still requires begin_operation's locked wallet/root checks.
        """
        return await conn.fetchval(
            """SELECT COALESCE((SELECT sum(CASE WHEN o.status='pending' THEN o.maximum_nanos
                       ELSE COALESCE(o.observed_nanos,0) END)
                   FROM billing_operations o WHERE o.run_id=b.run_id),0)
               FROM billing_run_budgets b WHERE b.run_id=$1
                 AND b.terms->>'funding'='per_operation_v1'""",
            run_id,
        )

    async def begin_operation(self, conn, *, run_id, operation_id, kind, maximum):
        """Reserve a paid unit before dispatch. An existing intent is not permission to retry."""
        async with conn.transaction():
            budget = await conn.fetchrow(
                "SELECT * FROM billing_run_budgets WHERE run_id=$1", run_id
            )
            if not budget:
                return None
            terms = object_value(budget["terms"])
            session = session_funded(terms)
            if session and (budget["root_run_id"] != run_id or kind != "codex_api"):
                raise BillingError(
                    "unmetered_operation", "This session only funds its own model calls."
                )
            # A session's entire authorization is already held. Its calls only lock
            # the run budget; no shared-wallet mutation or repeated funding occurs.
            account = await conn.fetchrow(
                "SELECT * FROM billing_accounts WHERE workspace_id=$1"
                if session
                else "SELECT * FROM billing_accounts WHERE workspace_id=$1 FOR UPDATE",
                budget["workspace_id"],
            )
            root = await conn.fetchrow(
                "SELECT * FROM billing_run_budgets WHERE run_id=$1 FOR UPDATE",
                budget["root_run_id"],
            )
            run = await conn.fetchrow(
                """SELECT status, started_by_clerk_user_id, trigger_source, project_workflow_id
                   FROM workflow_runs WHERE id=$1""",
                run_id,
            )
            if (
                not run
                or run["status"] not in {"pending", "running"}
                or root["status"] != "reserved"
                or account["status"] != "active"
                or not getattr(self.settings, "billing_test_enabled", False)
            ):
                raise BillingError("spending_stopped", "No additional paid work is authorized.")
            await self.require_spending_actor(conn, run, budget["project_id"])
            if await conn.fetchval("SELECT id FROM billing_operations WHERE id=$1", operation_id):
                raise BillingError(
                    "operation_already_attempted",
                    "Recover the existing paid operation; do not purchase it again.",
                )
            if kind not in terms.get("operations", [terms["kind"]]):
                raise BillingError(
                    "unmetered_operation", "This operation is outside the quoted profile."
                )
            if session:
                # This is remaining customer authority, not a supplier-cost forecast.
                # One pending response occupies it until verified usage arrives.
                amount = root["maximum_nanos"] - root["committed_nanos"]
                if amount <= 0:
                    pending = await conn.fetchval(
                        "SELECT true FROM billing_operations WHERE root_run_id=$1 "
                        "AND status='pending' LIMIT 1",
                        run_id,
                    )
                    raise BillingError(
                        "usage_pending" if pending else "run_limit",
                        "A prior API request is active or unconfirmed."
                        if pending
                        else "This session has reached its spending maximum.",
                        409 if pending else 402,
                    )
                # A request holds its own most (a full context and a maximum response), not
                # the whole remainder, so a lead agent and its subagents can run side by side
                # inside one session ceiling. With less room left than that, it holds the rest.
                own = maximum(terms) if callable(maximum) else maximum
                if type(own) is int and 0 < own < amount:
                    amount = own
            else:
                amount = maximum(terms) if callable(maximum) else maximum
            if type(amount) is not int or amount < 0:
                raise ValueError("invalid operation maximum")
            own_committed = (
                root["committed_nanos"]
                if session
                else await conn.fetchval(
                    """SELECT COALESCE(sum(CASE WHEN status='pending' THEN maximum_nanos
                    ELSE COALESCE(observed_nanos,0) END),0)
                   FROM billing_operations WHERE run_id=$1""",
                    run_id,
                )
            )
            if own_committed + amount > terms["maximum_nanos"]:
                raise BillingError(
                    "run_limit", "This step has reached its quoted spending maximum.", 402
                )
            policy = await conn.fetchrow(
                "SELECT * FROM billing_project_policies WHERE project_id=$1", budget["project_id"]
            )
            period = datetime.now(UTC).date().replace(day=1)
            exposure = await conn.fetchval(
                """SELECT COALESCE(sum(CASE
                    WHEN status='settled'
                      AND settled_at >= ($2::date::timestamp AT TIME ZONE 'UTC') THEN charged_nanos
                    WHEN status<>'settled' AND terms->>'funding'='per_operation_v1'
                      THEN LEAST(maximum_nanos,
                        ((committed_nanos + CASE WHEN committed_nanos>0
                          THEN (terms->>'execution_fee_nanos')::bigint ELSE 0 END
                          + 9999999) / 10000000) * 10000000)
                    WHEN status<>'settled' THEN maximum_nanos ELSE 0 END),0)
                   FROM billing_run_budgets WHERE project_id=$1 AND run_id=root_run_id""",
                budget["project_id"],
                period,
            )
            root_terms = object_value(root["terms"])
            root_run = (
                run
                if root["run_id"] == run_id
                else await conn.fetchrow(
                    "SELECT trigger_source FROM workflow_runs WHERE id=$1", root["run_id"]
                )
            )
            added_liability = liability(root_terms, root["committed_nanos"] + amount) - liability(
                root_terms, root["committed_nanos"]
            )
            if (
                not policy
                or root["committed_nanos"] + amount + terms["execution_fee_nanos"]
                > policy["per_run_nanos"]
                or exposure + added_liability > policy["monthly_nanos"]
                or (
                    root_run["trigger_source"] == "schedule"
                    and (policy["schedule_max_nanos"] or 0)
                    < (
                        liability(root_terms, root["committed_nanos"] + amount)
                        if incremental(root_terms)
                        else root["maximum_nanos"]
                    )
                )
            ):
                raise BillingError(
                    "project_limit", "Current project limits block further spending."
                )
            if (
                root["committed_nanos"] + amount + terms["execution_fee_nanos"]
                > root["maximum_nanos"]
            ):
                raise BillingError(
                    "run_limit", "The next paid operation would exceed this run's maximum.", 402
                )
            if incremental(root_terms):
                # An invoiced wallet's usage is billed afterwards; only its limits stop it.
                if (
                    account["funding"] != "invoiced"
                    and account["balance_nanos"] - account["reserved_nanos"] < added_liability
                ):
                    raise BillingError(
                        "insufficient_funds",
                        "Not enough credits for the next paid step. No new call was made; "
                        "completed work is preserved. Add credits before further paid work.",
                        402,
                    )
                await conn.execute(
                    """UPDATE billing_accounts SET reserved_nanos=reserved_nanos+$2
                       WHERE workspace_id=$1""",
                    root["workspace_id"],
                    added_liability,
                )
            await conn.execute(
                "UPDATE billing_run_budgets SET committed_nanos=committed_nanos+$2 WHERE run_id=$1",
                root["run_id"],
                amount,
            )
            await conn.execute(
                """INSERT INTO billing_operations(id, run_id, root_run_id, kind, maximum_nanos)
                   VALUES($1,$2,$3,$4,$5)""",
                operation_id,
                run_id,
                root["run_id"],
                kind,
                amount,
            )
            return terms

    async def observe_operation(self, conn, *, operation_id, nanos, observation):
        if nanos is None:
            return  # A missing supplier response retains its justified pending liability.
        if type(nanos) is not int or nanos < 0:
            raise ValueError("invalid observation")
        async with conn.transaction():
            operation = await conn.fetchrow(
                "SELECT * FROM billing_operations WHERE id=$1", operation_id
            )
            if not operation:
                return
            workspace_id = await conn.fetchval(
                "SELECT workspace_id FROM billing_run_budgets WHERE run_id=$1",
                operation["root_run_id"],
            )
            terms = object_value(
                await conn.fetchval(
                    "SELECT terms FROM billing_run_budgets WHERE run_id=$1",
                    operation["root_run_id"],
                )
            )
            # Every wallet mutation follows account -> root -> operation lock order.
            # Session observations only change their already-funded root and receipt.
            if not session_funded(terms):
                await conn.fetchrow(
                    "SELECT workspace_id FROM billing_accounts WHERE workspace_id=$1 FOR UPDATE",
                    workspace_id,
                )
            root = await conn.fetchrow(
                "SELECT * FROM billing_run_budgets WHERE run_id=$1 FOR UPDATE",
                operation["root_run_id"],
            )
            operation = await conn.fetchrow(
                "SELECT * FROM billing_operations WHERE id=$1 FOR UPDATE", operation_id
            )
            if operation["status"] != "pending" or root["status"] == "settled":
                return
            # Supplier overage is Tin's loss, not a larger customer authorization.
            billable = min(nanos, operation["maximum_nanos"])
            terms = object_value(root["terms"])
            if incremental(terms):
                delta = liability(
                    terms, root["committed_nanos"] - operation["maximum_nanos"] + billable
                ) - liability(terms, root["committed_nanos"])
                await conn.execute(
                    """UPDATE billing_accounts SET reserved_nanos=reserved_nanos+$2
                       WHERE workspace_id=$1""",
                    workspace_id,
                    delta,
                )
            await conn.execute(
                """UPDATE billing_operations SET status='observed', observed_nanos=$2,
                   observation=$3::jsonb WHERE id=$1 AND status='pending'""",
                operation_id,
                billable,
                json.dumps({**observation, "overage_absorbed_nanos": nanos - billable}),
            )
            await conn.execute(
                """UPDATE billing_run_budgets SET committed_nanos=committed_nanos-$2+$3
                   WHERE run_id=$1""",
                root["run_id"],
                operation["maximum_nanos"],
                billable,
            )

    async def absorb_operation(self, conn, *, operation_id, reason):
        """Close a session's request whose cost will never be known.

        A Codex session's request holds everything the session has left, so an unanswered one
        would end the session. Its cost is recorded as unknown, not as zero, and Tin bears it;
        what it held funds the session's next request. The session's maximum doesn't grow.
        """
        async with conn.transaction():
            root = await conn.fetchrow(
                """SELECT * FROM billing_run_budgets
                   WHERE run_id=(SELECT root_run_id FROM billing_operations WHERE id=$1)
                   FOR UPDATE""",
                operation_id,
            )
            if (
                root is None
                or root["status"] == "settled"
                or not session_funded(object_value(root["terms"]))
            ):
                return
            held = await conn.fetchval(
                """UPDATE billing_operations SET status='absorbed', observation=$2::jsonb
                   WHERE id=$1 AND status='pending' RETURNING maximum_nanos""",
                operation_id,
                json.dumps({"cost": "unknown", "absorbed_reason": reason}),
            )
            if held is not None:
                await conn.execute(
                    """UPDATE billing_run_budgets SET committed_nanos=committed_nanos-$2
                       WHERE run_id=$1""",
                    root["run_id"],
                    held,
                )

    async def settle(self, root_id):
        async with self.db.pool.acquire() as conn, conn.transaction():
            initial = await conn.fetchrow(
                "SELECT * FROM billing_run_budgets WHERE run_id=$1 AND root_run_id=$1", root_id
            )
            if not initial:
                return None
            account = await conn.fetchrow(
                "SELECT * FROM billing_accounts WHERE workspace_id=$1 FOR UPDATE",
                initial["workspace_id"],
            )
            root = await conn.fetchrow(
                "SELECT * FROM billing_run_budgets WHERE run_id=$1 FOR UPDATE", root_id
            )
            if root["status"] == "settled":
                return root["charged_nanos"]
            # ads.launch makes its metered Google Ads calls after approval, so its budget
            # must stay open while it waits for review.
            active = await conn.fetchval(
                """SELECT true FROM billing_run_budgets b JOIN workflow_runs r ON r.id=b.run_id
                   WHERE b.root_run_id=$1
                     AND (r.status IN ('pending','running','paused')
                          OR (r.status='needs_input'
                              AND (b.terms->>'kind'='parent'
                                   OR r.executor IN ('project.task', 'ads.launch')))
                          OR (r.lease_active AND r.status<>'needs_input'))
                   LIMIT 1""",
                root_id,
            )
            if active:
                return None
            # The usage receipt is durable before its billing projection. Repair that
            # write gap without contacting the provider or buying another attempt.
            observations = await conn.fetch(
                """SELECT o.id, o.kind, o.run_id, e.operation, e.result, b.terms
                   FROM billing_operations o
                   JOIN effect_receipts e ON e.execution_key=o.id
                   JOIN billing_run_budgets b ON b.run_id=o.run_id
                   WHERE o.root_run_id=$1 AND o.status='pending' AND e.result IS NOT NULL""",
                root_id,
            )
            expected_operations = {
                "native_model": {"native_model_usage_v1", "external_usage_v1"},
                "isolated_codex": {"isolated_codex_attempt_v1"},
                "codex_api": {"codex_api_usage_v1"},
                "tool": {"external_usage_v1"},
            }
            for item in observations:
                record = object_value(item["result"])
                if item["operation"] not in expected_operations.get(
                    item["kind"], set()
                ) or record.get("run_id") != str(item["run_id"]):
                    continue
                priced = receipt_charge(object_value(item["terms"]), item["kind"], record)
                if priced is not None:
                    await self.observe_operation(
                        conn, operation_id=item["id"], nanos=priced[0], observation=priced[1]
                    )
            operations = await conn.fetch(
                "SELECT * FROM billing_operations WHERE root_run_id=$1", root_id
            )
            root = await conn.fetchrow("SELECT * FROM billing_run_budgets WHERE run_id=$1", root_id)
            unknown = any(op["status"] == "pending" for op in operations)
            if unknown and datetime.now(UTC) < root["reconcile_by"]:
                await conn.execute(
                    """UPDATE billing_run_budgets SET status='pending'
                       WHERE root_run_id=$1 AND status<>'settled'""",
                    root_id,
                )
                return None
            terms = object_value(root["terms"])
            subtotal = sum(op["observed_nanos"] or 0 for op in operations)
            # No paid operation, no fee. Unknown-only work is not converted into a charge.
            subtotal += (
                terms["execution_fee_nanos"]
                if (subtotal > 0 or not incremental(terms))
                and any(op["status"] == "observed" for op in operations)
                else 0
            )
            charge = final_charge(subtotal, root["maximum_nanos"])
            await self.post_ledger(
                conn,
                account=account,
                event_key=f"run:{root_id}:charge",
                kind="charge",
                amount=-charge,
                project_id=root["project_id"],
                run_id=root_id,
            )
            # Spend nonrefundable welcome credits first, then paid top-ups oldest-first.
            # A later welcome grant must not make previously spent cash refundable.
            from tin_lite.billing_contracts import NANOS_PER_CENT

            welcome_used = min(charge, account["welcome_remaining_nanos"])
            if welcome_used:
                await conn.execute(
                    """UPDATE billing_accounts
                       SET welcome_remaining_nanos=welcome_remaining_nanos-$2
                       WHERE workspace_id=$1""",
                    root["workspace_id"],
                    welcome_used,
                )
            remaining = (charge - welcome_used) // NANOS_PER_CENT
            payments = await conn.fetch(
                """SELECT * FROM billing_payments WHERE workspace_id=$1 AND status='paid'
                   ORDER BY created_at, id FOR UPDATE""",
                root["workspace_id"],
            )
            for payment in payments:
                available = max(
                    0,
                    payment["amount_cents"]
                    - payment["consumed_cents"]
                    - payment["refunded_cents"]
                    - payment["refund_reserved_cents"],
                )
                used = min(available, remaining)
                if used:
                    await conn.execute(
                        "UPDATE billing_payments SET consumed_cents=consumed_cents+$2 WHERE id=$1",
                        payment["id"],
                        used,
                    )
                    remaining -= used
                if not remaining:
                    break
            await conn.execute(
                """UPDATE billing_accounts SET reserved_nanos=reserved_nanos-$2
                   WHERE workspace_id=$1""",
                root["workspace_id"],
                liability(terms, root["committed_nanos"]),
            )
            await conn.execute(
                """UPDATE billing_operations SET status='absorbed'
                   WHERE root_run_id=$1 AND status='pending'""",
                root_id,
            )
            await conn.execute(
                """UPDATE billing_run_budgets SET status='settled',
                   charged_nanos=CASE WHEN run_id=$1 THEN $2::bigint ELSE 0 END,
                   settled_at=now() WHERE root_run_id=$1 AND status<>'settled'""",
                root_id,
                charge,
            )
            return charge

    async def post_ledger(
        self,
        conn,
        *,
        account,
        event_key,
        kind,
        amount,
        project_id=None,
        run_id=None,
        reference=None,
    ):
        """Caller holds account FOR UPDATE in the surrounding transaction."""
        prior = await conn.fetchrow("SELECT * FROM billing_ledger WHERE event_key=$1", event_key)
        if prior:
            if prior["workspace_id"] != account["workspace_id"] or prior["amount_nanos"] != amount:
                raise BillingError(
                    "ledger_conflict", "This financial event has different recorded terms."
                )
            return False
        balance = await conn.fetchval(
            """UPDATE billing_accounts SET balance_nanos=balance_nanos+$2
               WHERE workspace_id=$1 RETURNING balance_nanos""",
            account["workspace_id"],
            amount,
        )
        await conn.execute(
            """INSERT INTO billing_ledger(workspace_id, project_id, run_id, event_key, kind,
                   amount_nanos, balance_after_nanos, reference) VALUES($1,$2,$3,$4,$5,$6,$7,$8)""",
            account["workspace_id"],
            project_id,
            run_id,
            event_key,
            kind,
            amount,
            balance,
            reference,
        )
        return True

    # Roots settled per reconciliation pass.
    RECONCILE_BATCH = 100

    async def reconcile(self):
        # Roots still inside their unknown-usage window can't settle yet, so they go last. Put
        # first by their earlier deadlines, a provider incident's worth of them held every slot
        # for up to a day and no other workspace's finished runs settled.
        rows = await self.db.pool.fetch(
            """SELECT b.run_id FROM billing_run_budgets b
               WHERE b.run_id=b.root_run_id AND b.status<>'settled'
                 AND NOT EXISTS (SELECT 1 FROM billing_run_budgets child
                     JOIN workflow_runs r ON r.id=child.run_id
                     WHERE child.root_run_id=b.run_id
                       AND (r.status IN ('pending','running','paused')
                            OR (r.status='needs_input'
                                AND (child.terms->>'kind'='parent'
                                     OR r.executor IN ('project.task', 'ads.launch')))
                            OR (r.lease_active AND r.status<>'needs_input')))
               ORDER BY (b.status = 'pending' AND b.reconcile_by > now()),
                        b.reconcile_by, b.created_at
               LIMIT $1""",
            self.RECONCILE_BATCH,
        )
        for row in rows:
            await self.settle(row["run_id"])

    async def run_charge(self, run_id, actor):
        async with self.db.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT project_id, executor FROM workflow_runs WHERE id=$1", run_id
            )
            if not row:
                raise LookupError("run not found")
            try:
                await self.require_project(conn, row["project_id"], actor)
            except LookupError:
                # The same answer as a missing run: never confirm another project's run.
                raise LookupError("run not found") from None
            budget = await conn.fetchrow(
                "SELECT * FROM billing_run_budgets WHERE run_id=$1", run_id
            )
            if not budget:
                from tin_lite.free_workflows import included_execution

                included = await included_execution(self.db, run_id, conn=conn)
                if included:
                    return {
                        "run_id": str(run_id),
                        "root_run_id": included["root_run_id"],
                        "billing": "included",
                        "reason": included.get("reason", "onboarding"),
                        "charged_usd": "0.00",
                        "maximum_usd": "0.00",
                    }
                if row["executor"] in CONNECTED_ACCOUNT_EXECUTORS:
                    return {"run_id": str(run_id), "billing": "included", "charged_usd": "0.00"}
                return {"run_id": str(run_id), "billing": "not_enrolled", "charged_usd": None}
            root = await conn.fetchrow(
                "SELECT * FROM billing_run_budgets WHERE run_id=$1", budget["root_run_id"]
            )
            terms = object_value(root["terms"])
            return {
                "run_id": str(run_id),
                "root_run_id": str(root["run_id"]),
                "mode": self.mode,
                "status": "in_progress"
                if (incremental(terms) or session_funded(terms)) and root["status"] == "reserved"
                else root["status"],
                "estimated_usd": usd(
                    terms.get("estimate", {}).get("amount_nanos", root["maximum_nanos"])
                ),
                "usage_so_far_usd": usd(
                    sum(
                        row["observed_nanos"] or 0
                        for row in await conn.fetch(
                            "SELECT observed_nanos FROM billing_operations WHERE root_run_id=$1",
                            root["run_id"],
                        )
                    )
                ),
                "maximum_usd": usd(root["maximum_nanos"]),
                "charged_usd": usd(root["charged_nanos"])
                if root["charged_nanos"] is not None
                else None,
                "released_usd": usd(root["maximum_nanos"] - root["charged_nanos"])
                if root["status"] == "settled" and not (incremental(terms) or session_funded(terms))
                else None,
                "included_in_parent": run_id != root["run_id"],
                "rate_card": object_value(budget["terms"])["rate_card"],
            }

    async def overview(self, project_id, actor):
        async with (
            self.db.pool.acquire() as conn,
            conn.transaction(isolation="repeatable_read", readonly=True),
        ):
            project = await self.require_project(conn, project_id, actor)
            account = await conn.fetchrow(
                "SELECT * FROM billing_accounts WHERE workspace_id=$1", project["workspace_id"]
            )
            if not account:
                return {"enabled": False, "mode": "disabled"}
            admin = account["admin_clerk_user_id"] == actor and await conn.fetchval(
                "SELECT true FROM workspace_memberships WHERE workspace_id=$1 AND clerk_user_id=$2",
                project["workspace_id"],
                actor,
            )
            policies = await conn.fetch(
                """SELECT p.id, CASE WHEN EXISTS (SELECT 1 FROM project_memberships m
                    WHERE m.project_id=p.id AND m.clerk_user_id=$2)
                    THEN p.name ELSE NULL END AS name,
                    b.revision, b.per_run_nanos, b.monthly_nanos, b.schedule_max_nanos
                   FROM projects p LEFT JOIN billing_project_policies b ON b.project_id=p.id
                   WHERE p.workspace_id=$1 AND p.deleted_at IS NULL AND ($3 OR p.id=$4)
                   ORDER BY p.created_at, p.id LIMIT 100""",
                project["workspace_id"],
                actor,
                bool(admin),
                project_id,
            )
            # An admin reads the whole wallet. Each row says whose it is: this project, another
            # project (named only to its members, like run IDs), or the workspace itself.
            transactions = await conn.fetch(
                """SELECT l.id, l.kind, l.amount_nanos, l.balance_after_nanos, l.created_at,
                    CASE WHEN l.project_id=$2 THEN l.run_id ELSE NULL END AS run_id,
                    CASE WHEN l.project_id IS NULL THEN 'workspace'
                         WHEN l.project_id=$2 THEN 'project' ELSE 'other_project' END AS scope,
                    CASE WHEN l.project_id=$2 OR EXISTS (SELECT 1 FROM project_memberships m
                        WHERE m.project_id=l.project_id AND m.clerk_user_id=$4)
                      THEN l.project_id ELSE NULL END AS project_id
                   FROM billing_ledger l WHERE l.workspace_id=$1 AND ($3 OR l.project_id=$2)
                   ORDER BY l.id DESC LIMIT 100""",
                project["workspace_id"],
                project_id,
                bool(admin),
                actor,
            )
            spent = await conn.fetchval(
                """SELECT COALESCE(-sum(amount_nanos),0) FROM billing_ledger WHERE project_id=$1
                   AND kind='charge' AND created_at>=date_trunc('month',
                       now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'""",
                project_id,
            )
            result = {
                "enabled": True,
                "run_billing_enabled": account["run_billing_enabled"],
                "mode": self.mode,
                "currency": "USD",
                "is_admin": bool(admin),
                "workspace_id": str(project["workspace_id"]),
                "project_id": str(project_id),
                "spent_this_month_usd": usd(spent),
                "status": account["status"],
                "funding": account["funding"],
                "policies": [
                    {
                        **dict(p),
                        "id": str(p["id"]),
                        "name": p["name"] or f"Project {str(p['id'])[:8]}",
                        "per_run_usd": usd(p["per_run_nanos"])
                        if p["per_run_nanos"] is not None
                        else None,
                        "monthly_usd": usd(p["monthly_nanos"])
                        if p["monthly_nanos"] is not None
                        else None,
                        "schedule_max_usd": usd(p["schedule_max_nanos"])
                        if p["schedule_max_nanos"] is not None
                        else None,
                    }
                    for p in policies
                ],
                "transactions": [
                    {
                        "id": t["id"],
                        "kind": t["kind"],
                        "amount_usd": usd(t["amount_nanos"]),
                        "balance_after_usd": usd(t["balance_after_nanos"]) if admin else None,
                        "run_id": str(t["run_id"]) if t["run_id"] else None,
                        "scope": t["scope"],
                        "project_id": str(t["project_id"]) if t["project_id"] else None,
                        "created_at": t["created_at"].isoformat(),
                    }
                    for t in transactions
                ],
            }
            if admin:
                credits = await self.wallet_credits(conn, account)
                result.update(
                    available_usd=usd(credits["available"]),
                    reserved_usd=usd(credits["reserved"]),
                    set_aside_usd=usd(credits["set_aside"]),
                )
                if credits["invoiced"]:
                    # Credits left are spent first. After that, used_usd is charged usage
                    # not yet invoiced and paid; runs in progress add to it as they settle.
                    result.update(
                        credits_left_usd=usd(max(account["balance_nanos"], 0)),
                        used_usd=usd(max(-account["balance_nanos"], 0)),
                        workspace_spent_this_month_usd=usd(
                            await conn.fetchval(
                                """SELECT COALESCE(-sum(amount_nanos),0) FROM billing_ledger
                                   WHERE workspace_id=$1 AND kind='charge'
                                     AND created_at>=date_trunc('month',
                                       now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'""",
                                project["workspace_id"],
                            )
                        ),
                    )
                else:
                    result.update(topup_min_cents=1000, topup_max_cents=100000)
            return result
