"""Promotional credits people claim for themselves, such as a hackathon's $300.

An operator opens a campaign (`tin-lite promo-campaign`) with an amount, a cap and a gate. A
signed-in person claims it once (the dashboard posts the `promo` value from their sign-up link).
When the gate passes, the claim is granted in the same transaction as a promo_credit ledger
row; otherwise it is held with a reason until the gate passes or an operator decides it:

- sponsorship_pending: the campaign's sponsorship is not confirmed yet.
- not_on_list: a `list` campaign, and none of the person's verified emails is on the
  organizer's participant list.
- over_cap: the campaign already granted max_claims.
- no_workspace: the person has no workspace they bill to yet; their next sign-in retries.

Held claims are checked again whenever an operator changes the campaign or its list, and an
operator can approve one past the list and cap, or refuse it. Tin keeps no participant emails:
the list is stored as SHA-256 digests of lowercased addresses.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from tin_lite import analytics
from tin_lite.billing_contracts import BillingError, digest, usd

logger = logging.getLogger(__name__)

SLUG = re.compile(r"[a-z0-9][a-z0-9-]{0,119}")
GATES = ("list", "open")
EMAIL = re.compile(r"[^@\s,;<>\"']+@[^@\s,;<>\"']+\.[^@\s,;<>\"']+")

VerifiedEmails = Callable[[str], Awaitable[list[str]]]


def email_digest(email: str) -> str:
    return hashlib.sha256(email.strip().lower().encode()).hexdigest()


def emails_in(text: str) -> list[str]:
    """Every email address in a participant export (CSV, one per line, or pasted text)."""
    return sorted({match.lower() for match in EMAIL.findall(text)})


def normal_slug(value: str) -> str | None:
    slug = (value or "").strip().lower()
    return slug if SLUG.fullmatch(slug) else None


def message(campaign: Any, state: str, reason: str | None) -> str:
    """The sentence the person sees about their claim."""
    name, amount = campaign["name"], f"${usd(campaign['amount_nanos']).removesuffix('.00')}"
    if state == "granted":
        return f"{amount} of credits from {name} are in your Billing."
    if state == "refused":
        return f"Your claim for {name}'s credits was not approved."
    held = {
        "sponsorship_pending": f"They arrive once {name}'s sponsorship is confirmed.",
        "not_on_list": (
            f"Your email isn't on {name}'s participant list, so someone at Tin will check it."
        ),
        "over_cap": f"All of {name}'s credits are claimed, so someone at Tin will check it.",
        "no_workspace": "They arrive once your project is ready.",
    }
    return f"Your claim for {amount} of credits from {name} is in. {held[reason or '']}"


class PromoClaims:
    def __init__(self, billing: Any, verified_emails: VerifiedEmails | None = None) -> None:
        self.billing = billing
        self.db = billing.db
        self.verified_emails = verified_emails

    # A person's claim.

    async def claim(self, clerk_user_id: str, slug: str, *, now: datetime | None = None) -> dict:
        """Claim a campaign's credits once. Repeating the claim returns its current state."""
        slug = normal_slug(slug) or ""
        campaign = await self.db.pool.fetchrow("SELECT * FROM promo_campaigns WHERE slug=$1", slug)
        if campaign is None:
            raise LookupError("no such promotion")
        existing = await self.db.pool.fetchval(
            "SELECT true FROM promo_claims WHERE slug=$1 AND clerk_user_id=$2",
            slug,
            clerk_user_id,
        )
        if not existing:
            now = now or datetime.now(UTC)
            if campaign["opens_at"] and now < campaign["opens_at"]:
                raise BillingError(
                    "promo_not_open", f"{campaign['name']}'s credits aren't open yet."
                )
            if campaign["closes_at"] and now >= campaign["closes_at"]:
                raise BillingError("promo_closed", f"{campaign['name']}'s credits are closed.")
        on_list = await self.on_list(slug, clerk_user_id) if campaign["gate"] == "list" else False
        async with self.db.pool.acquire() as conn, conn.transaction():
            if not await self.lock_user(conn, clerk_user_id):
                raise LookupError("this person has never signed in to Tin")
            inserted = await conn.fetchval(
                """INSERT INTO promo_claims(slug, clerk_user_id, state, reason, on_list)
                   VALUES($1,$2,'held','sponsorship_pending',$3)
                   ON CONFLICT(slug, clerk_user_id) DO NOTHING RETURNING true""",
                slug,
                clerk_user_id,
                on_list,
            )
            if not inserted and on_list:
                await conn.execute(
                    """UPDATE promo_claims SET on_list=true, updated_at=now()
                       WHERE slug=$1 AND clerk_user_id=$2 AND state='held'""",
                    slug,
                    clerk_user_id,
                )
            row, granted = await self.evaluate(conn, slug, clerk_user_id)
        if inserted:
            self.track("promo_credit_claimed", row, campaign)
        if granted:
            self.track("promo_credit_granted", row, campaign)
        return self.view(campaign, row)

    async def on_list(self, slug: str, clerk_user_id: str) -> bool:
        """Whether one of the person's verified emails is on the campaign's list."""
        if self.verified_emails is None:
            return False
        try:
            emails = await self.verified_emails(clerk_user_id)
        except Exception:
            # Clerk unavailable: hold the claim as not on the list; the next check retries.
            logger.warning("promo claim: verified emails unavailable for %s", clerk_user_id)
            return False
        if not emails:
            return False
        return bool(
            await self.db.pool.fetchval(
                """SELECT true FROM promo_campaign_entrants
                   WHERE slug=$1 AND email_digest=ANY($2::text[]) LIMIT 1""",
                slug,
                [email_digest(email) for email in emails],
            )
        )

    @staticmethod
    async def lock_user(conn, clerk_user_id: str) -> bool:
        # The lock the welcome and operator grants take first, so grants never interleave.
        return bool(
            await conn.fetchval(
                "SELECT true FROM tin_users WHERE clerk_user_id=$1 FOR UPDATE", clerk_user_id
            )
        )

    async def evaluate(self, conn, slug: str, clerk_user_id: str):
        """Grant a held claim whose gate passes, or record why it still waits.

        The caller holds the person's tin_users row. The campaign row is locked so the cap
        counts every grant made before this one. Returns (claim row, granted now).
        """
        campaign = await conn.fetchrow(
            "SELECT * FROM promo_campaigns WHERE slug=$1 FOR UPDATE", slug
        )
        claim = await conn.fetchrow(
            "SELECT * FROM promo_claims WHERE slug=$1 AND clerk_user_id=$2 FOR UPDATE",
            slug,
            clerk_user_id,
        )
        if claim["state"] != "held":
            return claim, False
        reason = None
        if not campaign["sponsorship_confirmed"]:
            reason = "sponsorship_pending"
        elif not claim["approved_by_operator"]:
            if campaign["gate"] == "list" and not claim["on_list"]:
                reason = "not_on_list"
            elif (
                await conn.fetchval(
                    "SELECT count(*) FROM promo_claims WHERE slug=$1 AND state='granted'", slug
                )
                >= campaign["max_claims"]
            ):
                reason = "over_cap"
        granted = False
        if reason is None:
            event_key = f"promo_claim:{digest([slug, clerk_user_id])}"
            workspace_id, granted = await self.billing.post_promo_credit(
                conn,
                clerk_user_id,
                campaign["amount_nanos"],
                event_key=event_key,
                reference=campaign["name"],
            )
            if workspace_id is None:
                reason = "no_workspace"
            else:
                return (
                    await conn.fetchrow(
                        """UPDATE promo_claims SET state='granted', reason=NULL,
                               ledger_event_key=$3, workspace_id=$4, granted_at=now(),
                               updated_at=now()
                           WHERE slug=$1 AND clerk_user_id=$2 RETURNING *""",
                        slug,
                        clerk_user_id,
                        event_key,
                        workspace_id,
                    ),
                    granted,
                )
        if reason == claim["reason"]:
            return claim, False
        return (
            await conn.fetchrow(
                """UPDATE promo_claims SET reason=$3, updated_at=now()
                   WHERE slug=$1 AND clerk_user_id=$2 RETURNING *""",
                slug,
                clerk_user_id,
                reason,
            ),
            False,
        )

    async def retry_held(self, clerk_user_id: str) -> int:
        """Grant the person's claims that waited for their workspace. Called after sign-in."""
        slugs = await self.db.pool.fetch(
            """SELECT slug FROM promo_claims
               WHERE clerk_user_id=$1 AND state='held' AND reason='no_workspace'""",
            clerk_user_id,
        )
        return sum([await self.recheck_one(row["slug"], clerk_user_id) for row in slugs])

    async def recheck_one(self, slug: str, clerk_user_id: str) -> int:
        async with self.db.pool.acquire() as conn, conn.transaction():
            await self.lock_user(conn, clerk_user_id)
            row, granted = await self.evaluate(conn, slug, clerk_user_id)
            campaign = await conn.fetchrow("SELECT * FROM promo_campaigns WHERE slug=$1", slug)
        if granted:
            self.track("promo_credit_granted", row, campaign)
        return int(granted)

    @staticmethod
    def view(campaign: Any, row: Any) -> dict:
        return {
            "campaign": campaign["slug"],
            "name": campaign["name"],
            "amount_usd": usd(campaign["amount_nanos"]),
            "state": row["state"],
            "reason": row["reason"],
            "message": message(campaign, row["state"], row["reason"]),
        }

    @staticmethod
    def track(event: str, row: Any, campaign: Any) -> None:
        analytics.capture(
            event,
            distinct_id=row["clerk_user_id"],
            properties={
                "campaign": campaign["slug"],
                "state": row["state"],
                "reason": row["reason"],
                "amount_usd": usd(campaign["amount_nanos"]),
                "approved_by_operator": row["approved_by_operator"],
            },
        )

    # Operator commands.

    async def save_campaign(
        self,
        slug: str,
        *,
        name: str | None = None,
        amount_nanos: int | None = None,
        max_claims: int | None = None,
        gate: str | None = None,
        sponsorship_confirmed: bool | None = None,
        opens_at: datetime | None = None,
        closes_at: datetime | None = None,
        allow_large: bool = False,
    ) -> dict:
        """Open a campaign, or change the fields given; held claims are rechecked at once."""
        from tin_lite.billing import PROMO_CREDIT_LIMIT_NANOS

        if normal_slug(slug) != slug:
            raise ValueError("Use a lowercase slug of letters, digits and hyphens.")
        current = await self.db.pool.fetchrow("SELECT * FROM promo_campaigns WHERE slug=$1", slug)
        fields = {
            "name": name.strip() if name is not None else None,
            "amount_nanos": amount_nanos,
            "max_claims": max_claims,
            "gate": gate,
            "sponsorship_confirmed": sponsorship_confirmed,
            "opens_at": opens_at,
            "closes_at": closes_at,
        }
        merged = {
            key: value if value is not None else (current[key] if current else None)
            for key, value in fields.items()
        }
        if merged["sponsorship_confirmed"] is None:
            merged["sponsorship_confirmed"] = False
        missing = [key for key in ("name", "amount_nanos", "max_claims", "gate") if not merged[key]]
        if missing:
            raise ValueError(f"A new campaign needs {', '.join(missing)}.")
        if merged["gate"] not in GATES:
            raise ValueError("The gate is list or open.")
        if merged["amount_nanos"] <= 0 or merged["max_claims"] <= 0:
            raise ValueError("The amount and the cap must be positive.")
        if merged["amount_nanos"] > PROMO_CREDIT_LIMIT_NANOS and not allow_large:
            raise ValueError(f"Amounts above ${usd(PROMO_CREDIT_LIMIT_NANOS)} need --allow-large.")
        await self.db.pool.execute(
            """INSERT INTO promo_campaigns(slug, name, amount_nanos, max_claims, gate,
                   sponsorship_confirmed, opens_at, closes_at)
               VALUES($1,$2,$3,$4,$5,$6,$7,$8)
               ON CONFLICT(slug) DO UPDATE SET name=$2, amount_nanos=$3, max_claims=$4,
                   gate=$5, sponsorship_confirmed=$6, opens_at=$7, closes_at=$8,
                   updated_at=now()""",
            slug,
            *merged.values(),
        )
        return {
            "campaign": slug,
            "name": merged["name"],
            "amount_usd": usd(merged["amount_nanos"]),
            "max_claims": merged["max_claims"],
            "gate": merged["gate"],
            "sponsorship_confirmed": merged["sponsorship_confirmed"],
            "opens_at": merged["opens_at"].isoformat() if merged["opens_at"] else None,
            "closes_at": merged["closes_at"].isoformat() if merged["closes_at"] else None,
            **await self.recheck(slug),
        }

    async def add_entrants(self, slug: str, emails: Iterable[str]) -> dict:
        """Add an organizer's participants and recheck claims that waited for the list."""
        digests = sorted({email_digest(email) for email in emails})
        if not await self.db.pool.fetchval("SELECT true FROM promo_campaigns WHERE slug=$1", slug):
            raise LookupError("no such campaign")
        added = await self.db.pool.fetchval(
            """WITH added AS (
                   INSERT INTO promo_campaign_entrants(slug, email_digest)
                   SELECT $1, unnest($2::text[]) ON CONFLICT DO NOTHING RETURNING 1)
               SELECT count(*) FROM added""",
            slug,
            digests,
        )
        held = await self.db.pool.fetch(
            """SELECT clerk_user_id FROM promo_claims
               WHERE slug=$1 AND state='held' AND NOT on_list""",
            slug,
        )
        for row in held:
            if await self.on_list(slug, row["clerk_user_id"]):
                await self.db.pool.execute(
                    """UPDATE promo_claims SET on_list=true, updated_at=now()
                       WHERE slug=$1 AND clerk_user_id=$2 AND state='held'""",
                    slug,
                    row["clerk_user_id"],
                )
        return {"campaign": slug, "participants_added": added, **await self.recheck(slug)}

    async def recheck(self, slug: str) -> dict:
        held = await self.db.pool.fetch(
            "SELECT clerk_user_id FROM promo_claims WHERE slug=$1 AND state='held' "
            "ORDER BY created_at, clerk_user_id",
            slug,
        )
        granted = 0
        for row in held:
            granted += await self.recheck_one(slug, row["clerk_user_id"])
        return {"granted_now": granted, **await self.counts(slug)}

    async def counts(self, slug: str) -> dict:
        rows = await self.db.pool.fetch(
            """SELECT coalesce(reason, state) AS bucket, count(*) AS n FROM promo_claims
               WHERE slug=$1 GROUP BY 1""",
            slug,
        )
        return {"claims": {row["bucket"]: row["n"] for row in rows}}

    async def claims(self, slug: str) -> list[dict]:
        rows = await self.db.pool.fetch(
            """SELECT * FROM promo_claims WHERE slug=$1
               ORDER BY state, reason NULLS FIRST, created_at, clerk_user_id""",
            slug,
        )
        return [
            {
                "clerk_user_id": row["clerk_user_id"],
                "state": row["state"],
                "reason": row["reason"],
                "on_list": row["on_list"],
                "approved_by_operator": row["approved_by_operator"],
                "claimed_at": row["created_at"].isoformat(),
                "granted_at": row["granted_at"].isoformat() if row["granted_at"] else None,
            }
            for row in rows
        ]

    async def decide(self, slug: str, clerk_user_id: str, *, approve: bool) -> dict:
        """Approve a held claim past the list and cap, or refuse it. A grant stays granted."""
        async with self.db.pool.acquire() as conn, conn.transaction():
            await self.lock_user(conn, clerk_user_id)
            claim = await conn.fetchrow(
                "SELECT * FROM promo_claims WHERE slug=$1 AND clerk_user_id=$2 FOR UPDATE",
                slug,
                clerk_user_id,
            )
            if claim is None:
                raise LookupError("this person has not claimed this campaign")
            if claim["state"] == "granted":
                raise BillingError("promo_granted", "This claim was already granted.")
            if approve:
                await conn.execute(
                    """UPDATE promo_claims SET state='held',
                           reason=coalesce(reason, 'sponsorship_pending'),
                           approved_by_operator=true, updated_at=now()
                       WHERE slug=$1 AND clerk_user_id=$2""",
                    slug,
                    clerk_user_id,
                )
                row, granted = await self.evaluate(conn, slug, clerk_user_id)
            else:
                row = await conn.fetchrow(
                    """UPDATE promo_claims SET state='refused', reason=NULL, updated_at=now()
                       WHERE slug=$1 AND clerk_user_id=$2 RETURNING *""",
                    slug,
                    clerk_user_id,
                )
                granted = False
            campaign = await conn.fetchrow("SELECT * FROM promo_campaigns WHERE slug=$1", slug)
        if granted:
            self.track("promo_credit_granted", row, campaign)
        return {"clerk_user_id": clerk_user_id, **self.view(campaign, row)}
