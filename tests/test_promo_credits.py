"""Promotional credits an operator grants, such as a hackathon's, using disposable Postgres only."""

import asyncio
from uuid import UUID, uuid4

import asyncpg
import pytest
from test_billing import ACTOR, finish, fund, quote, start
from test_billing import billed as billed
from test_procedure_publication import publication_db as publication_db

from tin_lite.billing_contracts import NANOS_PER_DOLLAR, BillingError
from tin_lite.cli import grant_credits

EMAIL = "builder@example.com"
REFERENCE = "hackathon:agents-sf:octocat"


def clerk(users):
    """A stand-in for Clerk's user lookup: emails to Clerk user IDs."""

    async def find(email):
        return users.get(email, [])

    return find


async def grant(f, *, amount="300", reference=REFERENCE, email=EMAIL, allow_large=False):
    return await grant_credits(
        f.billing,
        clerk({EMAIL: [ACTOR]}),
        email=email,
        amount_usd=amount,
        reference=reference,
        allow_large=allow_large,
    )


async def account(f):
    return await f.db.pool.fetchrow(
        "SELECT * FROM billing_accounts WHERE workspace_id=$1", f.project.workspace_id
    )


async def promo_rows(f):
    return await f.db.pool.fetch(
        "SELECT * FROM billing_ledger WHERE kind='promo_credit' ORDER BY id"
    )


async def test_grant_adds_the_amount_once_per_reference(billed):
    f = billed
    await f.db.record_tin_user(ACTOR)
    first = await grant(f)
    assert first == {
        "email": EMAIL,
        "workspace_id": str(f.project.workspace_id),
        "amount_usd": "300.00",
        "reference": REFERENCE,
        "status": "granted",
        "balance_usd": "300.00",
    }
    again = await asyncio.gather(*(grant(f) for _ in range(4)))
    assert {r["status"] for r in again} == {"already_granted"}
    assert {r["balance_usd"] for r in again} == {"300.00"}
    rows = await promo_rows(f)
    assert [(r["amount_nanos"], r["reference"]) for r in rows] == [
        (300 * NANOS_PER_DOLLAR, f"Promotional credit: {REFERENCE}")
    ]
    wallet = await account(f)
    assert wallet["balance_nanos"] == wallet["welcome_remaining_nanos"] == 300 * NANOS_PER_DOLLAR
    # The same reference with other terms is refused, and a new reference is a new grant.
    with pytest.raises(SystemExit, match="different terms"):
        await grant(f, amount="200")
    assert (await grant(f, reference="hackathon:agents-sf:hubot"))["balance_usd"] == "600.00"


async def test_concurrent_first_grants_post_once(billed):
    f = billed
    await f.db.record_tin_user(ACTOR)
    results = await asyncio.gather(*(grant(f) for _ in range(6)))
    assert sorted(r["status"] for r in results) == ["already_granted"] * 5 + ["granted"]
    assert len(await promo_rows(f)) == 1
    assert (await account(f))["balance_nanos"] == 300 * NANOS_PER_DOLLAR


async def test_reference_is_unique_in_the_database(billed):
    f = billed
    await f.db.record_tin_user(ACTOR)
    await grant(f)
    row = (await promo_rows(f))[0]
    with pytest.raises(asyncpg.UniqueViolationError):
        await f.db.pool.execute(
            """INSERT INTO billing_ledger(workspace_id, event_key, kind, amount_nanos,
                   balance_after_nanos) VALUES($1,$2,'promo_credit',$3,0)""",
            f.project.workspace_id,
            row["event_key"],
            row["amount_nanos"],
        )


async def test_reference_granted_to_someone_else_is_refused(billed):
    f, other = billed, "user_OtherBuilder"
    await f.db.record_tin_user(ACTOR)
    await f.db.record_tin_user(other)
    project_id = uuid4()
    await f.db.bootstrap_personal_project(
        workspace_id=uuid4(),
        workspace_name="Other workspace",
        project_id=project_id,
        name="Other project",
        state_repo_id=f"projects/{project_id}",
        clerk_user_id=other,
        reuse_existing=True,
    )
    await grant(f)
    with pytest.raises(SystemExit, match="different terms"):
        await grant_credits(
            f.billing,
            clerk({"other@example.com": [other]}),
            email="other@example.com",
            amount_usd="300",
            reference=REFERENCE,
            allow_large=False,
        )
    assert len(await promo_rows(f)) == 1


@pytest.mark.parametrize(
    "users", [{}, {EMAIL: ["user_NeverSignedIn"]}, {EMAIL: [ACTOR, "user_Twin"]}]
)
async def test_unknown_email_fails_without_writing(billed, users):
    f = billed
    await f.db.record_tin_user(ACTOR)
    before = await account(f)
    with pytest.raises(SystemExit):
        await grant_credits(
            f.billing,
            clerk(users),
            email=EMAIL,
            amount_usd="300",
            reference=REFERENCE,
            allow_large=False,
        )
    assert await f.db.pool.fetchval("SELECT count(*) FROM billing_ledger") == 0
    assert await account(f) == before


async def test_user_without_a_workspace_they_bill_to_gets_nothing(billed):
    f, member = billed, "user_InvitedBuilder"
    await f.db.record_tin_user(member)
    # A project member who does not bill the workspace must not receive its wallet.
    await f.db.pool.execute(
        "INSERT INTO project_memberships(project_id,clerk_user_id) VALUES($1,$2)",
        f.project.id,
        member,
    )
    with pytest.raises(SystemExit, match="no workspace they bill to"):
        await grant_credits(
            f.billing,
            clerk({EMAIL: [member]}),
            email=EMAIL,
            amount_usd="300",
            reference=REFERENCE,
            allow_large=False,
        )
    assert await f.db.pool.fetchval("SELECT count(*) FROM billing_ledger") == 0


async def test_wallet_is_opened_when_missing_without_enrolling_runs(billed):
    f = billed
    await f.db.pool.execute(
        "DELETE FROM billing_project_policies WHERE project_id=$1", f.project.id
    )
    await f.db.pool.execute(
        "DELETE FROM billing_accounts WHERE workspace_id=$1", f.project.workspace_id
    )
    await f.db.record_tin_user(ACTOR)
    assert (await grant(f))["status"] == "granted"
    wallet = await account(f)
    assert wallet["admin_clerk_user_id"] == ACTOR
    assert wallet["run_billing_enabled"] is False
    assert wallet["balance_nanos"] == 300 * NANOS_PER_DOLLAR
    overview = await f.billing.overview(f.project.id, ACTOR)
    assert overview["available_usd"] == "300.00"
    assert overview["transactions"][0]["kind"] == "promo_credit"


async def test_welcome_grant_later_adds_to_the_promo_credit(billed):
    f = billed
    await f.db.record_tin_user(ACTOR)
    await grant(f)
    f.settings.billing_welcome_credits_enabled = True
    assert await f.billing.grant_welcome_credit(ACTOR) is True
    wallet = await account(f)
    assert wallet["balance_nanos"] == wallet["welcome_remaining_nanos"] == 310 * NANOS_PER_DOLLAR
    assert (await grant(f))["status"] == "already_granted"


async def test_promo_credit_is_in_the_balance_and_spent_before_cash(billed):
    f = billed
    await f.db.record_tin_user(ACTOR)
    payment, _ = await fund(f, 1000)
    assert (await grant(f))["balance_usd"] == "310.00"
    assert (await f.billing.overview(f.project.id, ACTOR))["available_usd"] == "310.00"
    run = await start(f, await quote(f))
    async with f.db.pool.acquire() as conn:
        await f.billing.begin_operation(
            conn,
            run_id=run.id,
            operation_id="promo-spend",
            kind="isolated_codex",
            maximum=NANOS_PER_DOLLAR,
        )
        await f.billing.observe_operation(
            conn, operation_id="promo-spend", nanos=480_000_000, observation={}
        )
    await finish(f, run)
    assert await f.billing.settle(run.id) == 500_000_000
    wallet = await account(f)
    assert wallet["balance_nanos"] == 309_500_000_000
    assert wallet["welcome_remaining_nanos"] == 299_500_000_000
    assert (
        await f.db.pool.fetchval(
            "SELECT consumed_cents FROM billing_payments WHERE id=$1", UUID(payment["id"])
        )
        == 0
    )
    # Only the cash is refundable, never the promotional credit.
    assert (await f.payments.list_payments(f.project.workspace_id, ACTOR))[0][
        "refundable_usd"
    ] == "10.00"


async def test_amount_must_be_positive_and_bounded(billed):
    f = billed
    await f.db.record_tin_user(ACTOR)
    for amount in ("0", "-5", "abc", "1000.01"):
        with pytest.raises(SystemExit):
            await grant(f, amount=amount)
    assert await f.db.pool.fetchval("SELECT count(*) FROM billing_ledger") == 0
    assert (await grant(f, amount="1000"))["status"] == "granted"
    large = await grant(f, amount="1500", reference="sponsor:large", allow_large=True)
    assert large["balance_usd"] == "2500.00"
    with pytest.raises(BillingError) as error:
        await f.billing.grant_promo_credit(ACTOR, 1, reference=" ")
    assert error.value.code == "invalid_reference"
