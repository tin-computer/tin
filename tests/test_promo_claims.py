"""Promotional credits people claim from a sign-up link, using disposable Postgres only."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from test_billing import ACTOR
from test_billing import billed as billed
from test_private_workflows import app
from test_procedure_publication import publication_db as publication_db

from tin_lite.billing_contracts import NANOS_PER_DOLLAR, BillingError
from tin_lite.cli import promo_command
from tin_lite.promo_claims import PromoClaims, email_digest, emails_in

SLUG = "agents-sf"
EMAIL = "builder@example.com"


def claims_for(f, emails=None):
    """PromoClaims with a stand-in for Clerk's verified emails per user."""
    emails = emails if emails is not None else {ACTOR: [EMAIL]}

    async def verified(user_id):
        return emails.get(user_id, [])

    return PromoClaims(f.billing, verified)


async def open_campaign(claims, **overrides):
    fields = {
        "name": "Agents SF",
        "amount_nanos": 300 * NANOS_PER_DOLLAR,
        "max_claims": 50,
        "gate": "open",
        "sponsorship_confirmed": True,
        **overrides,
    }
    return await claims.save_campaign(SLUG, **fields)


async def promo_rows(f):
    return await f.db.pool.fetch("SELECT * FROM billing_ledger WHERE kind='promo_credit'")


async def balance(f):
    return await f.db.pool.fetchval(
        "SELECT balance_nanos FROM billing_accounts WHERE workspace_id=$1", f.project.workspace_id
    )


async def personal_user(f, user_id):
    """A second person who signed in and has their own personal workspace."""
    await f.db.record_tin_user(user_id)
    project_id = uuid4()
    await f.db.bootstrap_personal_project(
        workspace_id=uuid4(),
        workspace_name=f"{user_id} workspace",
        project_id=project_id,
        name=f"{user_id} project",
        state_repo_id=f"projects/{project_id}",
        clerk_user_id=user_id,
        reuse_existing=True,
    )


async def test_open_claim_is_granted_once(billed):
    f = billed
    claims = claims_for(f)
    await f.db.record_tin_user(ACTOR)
    await open_campaign(claims)
    results = await asyncio.gather(*(claims.claim(ACTOR, SLUG) for _ in range(5)))
    assert {r["state"] for r in results} == {"granted"}
    assert results[0]["message"] == "$300 of credits from Agents SF are in your Billing."
    rows = await promo_rows(f)
    assert [(r["amount_nanos"], r["reference"]) for r in rows] == [
        (300 * NANOS_PER_DOLLAR, "Promotional credit: Agents SF")
    ]
    assert await balance(f) == 300 * NANOS_PER_DOLLAR
    claim = await f.db.pool.fetchrow("SELECT * FROM promo_claims")
    assert claim["workspace_id"] == f.project.workspace_id
    assert claim["ledger_event_key"] == rows[0]["event_key"]


async def test_sponsorship_pending_holds_until_confirmed(billed):
    f = billed
    claims = claims_for(f)
    await f.db.record_tin_user(ACTOR)
    await open_campaign(claims, sponsorship_confirmed=False)
    held = await claims.claim(ACTOR, SLUG)
    assert (held["state"], held["reason"]) == ("held", "sponsorship_pending")
    assert "once Agents SF's sponsorship is confirmed" in held["message"]
    assert await promo_rows(f) == []
    saved = await claims.save_campaign(SLUG, sponsorship_confirmed=True)
    assert saved["granted_now"] == 1 and saved["claims"] == {"granted": 1}
    assert saved["name"] == "Agents SF" and saved["max_claims"] == 50
    assert (await claims.claim(ACTOR, SLUG))["state"] == "granted"
    assert len(await promo_rows(f)) == 1


async def test_list_gate_grants_listed_emails_and_holds_the_rest(billed):
    f, other = billed, "user_OtherBuilder"
    claims = claims_for(f, {ACTOR: ["Unlisted@Example.com", EMAIL], other: ["other@example.com"]})
    await f.db.record_tin_user(ACTOR)
    await personal_user(f, other)
    await open_campaign(claims, gate="list")
    added = await claims.add_entrants(SLUG, emails_in(f"name,email\nBuilder,{EMAIL.upper()}\n"))
    assert added["participants_added"] == 1
    assert (await claims.claim(ACTOR, SLUG))["state"] == "granted"
    held = await claims.claim(other, SLUG)
    assert (held["state"], held["reason"]) == ("held", "not_on_list")
    # The list holds digests only, never the address.
    stored = await f.db.pool.fetch("SELECT email_digest FROM promo_campaign_entrants")
    assert [r["email_digest"] for r in stored] == [email_digest(EMAIL)]
    later = await claims.add_entrants(SLUG, ["other@example.com", EMAIL])
    assert later["participants_added"] == 1 and later["granted_now"] == 1
    assert later["claims"] == {"granted": 2}


async def test_cap_holds_extra_claims_for_review(billed):
    f, other = billed, "user_OtherBuilder"
    claims = claims_for(f)
    await f.db.record_tin_user(ACTOR)
    await personal_user(f, other)
    await open_campaign(claims, max_claims=1)
    assert (await claims.claim(ACTOR, SLUG))["state"] == "granted"
    held = await claims.claim(other, SLUG)
    assert (held["state"], held["reason"]) == ("held", "over_cap")
    approved = await claims.decide(SLUG, other, approve=True)
    assert approved["state"] == "granted"
    assert len(await promo_rows(f)) == 2
    with pytest.raises(BillingError, match="already granted"):
        await claims.decide(SLUG, other, approve=False)


async def test_refused_claim_stays_refused_until_approved(billed):
    f = billed
    claims = claims_for(f, {})
    await f.db.record_tin_user(ACTOR)
    await open_campaign(claims, gate="list")
    assert (await claims.claim(ACTOR, SLUG))["reason"] == "not_on_list"
    refused = await claims.decide(SLUG, ACTOR, approve=False)
    assert refused["state"] == "refused"
    assert (await claims.claim(ACTOR, SLUG))["state"] == "refused"
    await claims.add_entrants(SLUG, [EMAIL])
    assert (await claims.claim(ACTOR, SLUG))["state"] == "refused"
    assert (await claims.decide(SLUG, ACTOR, approve=True))["state"] == "granted"


async def test_claim_waits_for_a_workspace_and_is_granted_at_next_sign_in(billed):
    f, newcomer = billed, "user_Newcomer"
    claims = claims_for(f)
    await f.db.record_tin_user(newcomer)
    await open_campaign(claims)
    held = await claims.claim(newcomer, SLUG)
    assert (held["state"], held["reason"]) == ("held", "no_workspace")
    await personal_user(f, newcomer)
    # Their next authenticated read (the dashboard's project list) retries the claim.
    await f.db.list_projects_for_user(newcomer)
    claim = await f.db.pool.fetchrow("SELECT * FROM promo_claims WHERE clerk_user_id=$1", newcomer)
    assert claim["state"] == "granted"
    assert (
        await f.db.pool.fetchval(
            "SELECT balance_nanos FROM billing_accounts WHERE workspace_id=$1",
            claim["workspace_id"],
        )
        == 300 * NANOS_PER_DOLLAR
    )


async def test_unknown_closed_and_unopened_campaigns_are_refused(billed):
    f = billed
    claims = claims_for(f)
    await f.db.record_tin_user(ACTOR)
    with pytest.raises(LookupError):
        await claims.claim(ACTOR, SLUG)
    now = datetime.now(UTC)
    await open_campaign(claims, opens_at=now + timedelta(days=1))
    with pytest.raises(BillingError, match="aren't open yet"):
        await claims.claim(ACTOR, SLUG)
    await claims.save_campaign(
        SLUG, opens_at=now - timedelta(days=2), closes_at=now - timedelta(days=1)
    )
    with pytest.raises(BillingError, match="are closed"):
        await claims.claim(ACTOR, SLUG)
    assert await f.db.pool.fetchval("SELECT count(*) FROM promo_claims") == 0


async def test_a_claim_made_in_time_is_granted_after_closing(billed):
    f = billed
    claims = claims_for(f)
    await f.db.record_tin_user(ACTOR)
    await open_campaign(claims, sponsorship_confirmed=False)
    await claims.claim(ACTOR, SLUG)
    now = datetime.now(UTC)
    await claims.save_campaign(SLUG, opens_at=now - timedelta(days=2), closes_at=now)
    assert (await claims.save_campaign(SLUG, sponsorship_confirmed=True))["granted_now"] == 1
    assert (await claims.claim(ACTOR, SLUG))["state"] == "granted"


async def test_campaign_fields_are_checked(billed):
    claims = claims_for(billed)
    with pytest.raises(ValueError, match="needs name, amount_nanos, max_claims, gate"):
        await claims.save_campaign(SLUG)
    with pytest.raises(ValueError, match="slug"):
        await claims.save_campaign("Agents SF", name="x", amount_nanos=1, max_claims=1, gate="open")
    with pytest.raises(ValueError, match="allow-large"):
        await open_campaign(claims, amount_nanos=1001 * NANOS_PER_DOLLAR)
    assert (await open_campaign(claims, amount_nanos=1001 * NANOS_PER_DOLLAR, allow_large=True))[
        "amount_usd"
    ] == "1001.00"


async def test_http_claim_and_refusals(billed):
    f = billed
    claims = claims_for(f)
    await f.db.record_tin_user(ACTOR)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app(f)), base_url="https://tin.test"
    ) as client:
        missing = await client.post("/api/promo-claims", json={"campaign": SLUG})
        assert missing.status_code == 404
        assert missing.json()["detail"]["message"] == "That offer isn't available."
        await open_campaign(claims, closes_at=datetime.now(UTC) - timedelta(minutes=1))
        closed = await client.post("/api/promo-claims", json={"campaign": SLUG})
        assert closed.status_code == 409
        assert closed.json()["detail"]["message"] == "Agents SF's credits are closed."
        await f.db.pool.execute("UPDATE promo_campaigns SET closes_at=NULL")
        granted = await client.post("/api/promo-claims", json={"campaign": f" {SLUG.upper()} "})
        assert granted.status_code == 200
        assert granted.json()["state"] == "granted"
        assert (await client.post("/api/promo-claims", json={})).status_code == 422


async def test_cli_commands(billed, tmp_path):
    f = billed
    claims = claims_for(f, {})
    await f.db.record_tin_user(ACTOR)

    async def find(email):
        return {EMAIL: [ACTOR]}.get(email, [])

    async def primary(user_id):
        return EMAIL if user_id == ACTOR else None

    def args(command, **values):
        base = {
            "command": command,
            "slug": SLUG,
            "name": None,
            "amount_usd": None,
            "max_claims": None,
            "gate": None,
            "confirmed": None,
            "opens": None,
            "closes": None,
            "allow_large": False,
        }
        return SimpleNamespace(**{**base, **values})

    created = await promo_command(
        claims,
        find,
        primary,
        args(
            "promo-campaign",
            name="Agents SF",
            amount_usd="300",
            max_claims=100,
            gate="list",
            confirmed=True,
            closes="2027-01-31T23:59:00+00:00",
        ),
    )
    assert created[0]["gate"] == "list" and created[0]["closes_at"] == "2027-01-31T23:59:00+00:00"
    with pytest.raises(SystemExit, match="UTC offset"):
        await promo_command(claims, find, primary, args("promo-campaign", opens="2027-01-01"))
    assert (await claims.claim(ACTOR, SLUG))["reason"] == "not_on_list"
    listed = await promo_command(claims, find, primary, args("promo-claims"))
    assert [(r["email"], r["reason"]) for r in listed] == [(EMAIL, "not_on_list")]
    roster = tmp_path / "participants.csv"
    roster.write_text("nobody here\n")
    with pytest.raises(SystemExit, match="no email addresses"):
        await promo_command(claims, find, primary, args("promo-participants", file=roster))
    decided = await promo_command(
        claims, find, primary, args("promo-decide", email=EMAIL, decision="approve")
    )
    assert decided[0]["state"] == "granted" and decided[0]["clerk_user_id"] == ACTOR
    with pytest.raises(SystemExit, match="0 Tin users"):
        await promo_command(
            claims, find, primary, args("promo-decide", email="x@example.com", decision="refuse")
        )
