"""Withdraw a member's connection requests nobody answered in three weeks.

LinkedIn limits how many requests an account may keep open, and a pile of them slows the
member's campaigns (campaign_run.pending_high). So the member's daily LinkedIn runs (profile
viewers and campaigns) take back the requests Tin sent for them that are still pending
`requests.CHECK_DAYS` after they went, a few at a time, by the invitation ID LinkedIn gave each
one. Only requests Tin sent are ever withdrawn, never one the member sent by hand.

It writes to the member's LinkedIn, so it follows their sending: nothing is withdrawn while
sending is off or paused, and LinkedIn's warning pauses it as a send's would. Trying one again
is harmless (it names one invitation, and only goes while LinkedIn still shows it pending), so
an interrupted try is repeated after `RETRY_AFTER`.

A withdrawn request reads `not_pending` with `withdrawn_at` set: it still counts as asked and
not accepted, and nobody on the project can ask that person again for `requests.REASK_DAYS`.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from tin_lite import linkedin_requests as requests
from tin_lite.connection_collection import CollectionError, account_of
from tin_lite.integrations import IntegrationAuthorizationError, IntegrationUpstreamError
from tin_lite.linkedin_engagers_activities import STOPS, saved_session
from tin_lite.linkedin_invitations import WITHDRAWALS_PER_READ, WithdrawalsResult
from tin_lite.workflow_inputs import WorkflowInputError

OPERATION = "linkedin_request_v1"
# What one member's account withdraws in a day: a little more than the most it can send, so an
# old pile shrinks while new requests age into it.
PER_DAY = 30
DAY = timedelta(hours=20)
# How long a request LinkedIn didn't withdraw waits for its next try.
RETRY_AFTER = timedelta(days=3)

_DUE = """status = 'sent' AND target IS NOT NULL
    AND invitation ~ '^urn:li:fsd_invitation:[0-9A-Za-z_-]{1,80}$'"""


async def claim(conn, project_id: UUID, member: str, now: datetime) -> list[dict]:
    """The next requests to withdraw, oldest first, marked tried before LinkedIn hears of them
    so two of the member's runs never take the same ones. Empty while sending is off or paused,
    and once the day's are done. Each says when Tin last tried it, if it did (`tried`)."""

    async with conn.transaction():
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
            f"linkedin-requests:{member}",
        )
        settings = await requests.sending(conn, project_id, member)
        if not settings["on"] or settings["paused"]:
            return []
        tried = await conn.fetchval(
            "SELECT count(*) FROM linkedin_requests WHERE member = $1 AND withdraw_tried_at > $2",
            member,
            now - DAY,
        )
        room = min(PER_DAY - tried, WITHDRAWALS_PER_READ)
        if room <= 0:
            return []
        rows = await conn.fetch(
            f"""SELECT id, target, invitation, withdraw_tried_at AS tried
                FROM linkedin_requests
                WHERE project_id = $1 AND member = $2 AND {_DUE} AND sent_at < $3
                  AND (withdraw_tried_at IS NULL OR withdraw_tried_at < $4)
                ORDER BY withdraw_tried_at NULLS FIRST, sent_at, id LIMIT $5""",  # noqa: S608
            project_id,
            member,
            now - timedelta(days=requests.CHECK_DAYS),
            now - RETRY_AFTER,
            room,
        )
        await conn.execute(
            "UPDATE linkedin_requests SET withdraw_tried_at = $2 WHERE id = ANY($1::uuid[])",
            [row["id"] for row in rows],
            now,
        )
    return [dict(row) for row in rows]


async def settle(
    conn,
    project_id: UUID,
    member: str,
    claimed: list[dict],
    outcomes: dict[str, str],
    now: datetime,
    *,
    run_id: UUID,
) -> dict[str, int]:
    """Record what LinkedIn did with each claimed request, by its ID as text. One it never
    reached is due again, as it was."""

    counts = {"withdrawn": 0, "accepted": 0, "left": 0}
    # LinkedIn says that they accepted, not when: the connections list dates it later
    # (requests.date_accepts).
    accepted: dict[str, datetime | None] = {}
    async with conn.transaction():
        for row in claimed:
            outcome = outcomes.get(str(row["id"]))
            if outcome == "connected":
                accepted[row["target"]] = None
            elif outcome in ("withdrawn", "gone"):
                # One that is gone after an earlier try was withdrawn by it; otherwise the
                # person declined it, or the member took it back by hand.
                ours = outcome == "withdrawn" or row["tried"] is not None
                request = await conn.fetchrow(
                    """UPDATE linkedin_requests SET status = 'not_pending', settled_at = $2,
                           withdrawn_at = CASE WHEN $3 THEN $2::timestamptz END
                       WHERE id = $1 AND status = 'sent' RETURNING *""",
                    row["id"],
                    now,
                    ours,
                )
                if request is not None:
                    await requests._relationship(conn, request, "none", run_id)
                    counts["withdrawn"] += ours
            else:
                counts["left"] += 1
                if outcome is None:
                    await conn.execute(
                        "UPDATE linkedin_requests SET withdraw_tried_at = $2 WHERE id = $1",
                        row["id"],
                        row["tried"],
                    )
        counts["accepted"] = await requests.accepted_from_list(
            conn, project_id, member, accepted, run_id=run_id
        )
    return counts


async def withdraw(db, settings, cipher, cloud, run, *, key: str) -> dict:
    """One receipted read of up to WITHDRAWALS_PER_READ withdrawals for the run's member
    (account_of). Returns {"withdrawn", "more"}: `more` while a full read went through, so the
    run asks again. LinkedIn objecting pauses the member's sending, as a send would."""

    nothing = {"withdrawn": 0, "more": False}
    member = account_of(run)
    async with db.effect_lock(key, OPERATION) as (conn, receipt):
        if receipt is not None:
            # A repeat of a read that already ran: what it left is tried again another day.
            saved = receipt.result or {}
            if receipt.status != "completed":
                if saved.get("sandbox_id"):
                    await cloud.cleanup(saved["sandbox_id"])
                await db.complete_effect(
                    conn, execution_key=key, result={"outcome": "error", "reason": "interrupted"}
                )
            return nothing
        try:
            session, actor = await saved_session(db, settings, cipher, run.project_id, member)
        except (IntegrationAuthorizationError, WorkflowInputError, IntegrationUpstreamError):
            return nothing
        now = datetime.now(UTC)
        claimed = await claim(conn, run.project_id, member, now)
        if not claimed:
            return nothing
        await db.start_effect(conn, execution_key=key, operation=OPERATION)
        try:
            raw = await cloud.engagement(
                conn,
                execution_key=key,
                run_id=run.id,
                session=session,
                packet={
                    "kind": "linkedin_withdraw",
                    "requests": [
                        {"member": row["target"], "invitation": row["invitation"]}
                        for row in claimed
                    ],
                    "actor": actor,
                },
            )
            answer = WithdrawalsResult.model_validate(raw)
        except (CollectionError, ValueError) as error:
            code = getattr(error, "code", "unsupported_contract")
            await db.complete_effect(
                conn, execution_key=key, result={"outcome": "error", "reason": code}
            )
            if code in STOPS:
                await requests.pause(conn, member, code)
            return nothing
        said = {item.invitation: item.outcome for item in answer.requests}
        counts = await settle(
            conn,
            run.project_id,
            member,
            claimed,
            {str(r["id"]): said[r["invitation"]] for r in claimed if r["invitation"] in said},
            now,
            run_id=run.id,
        )
        saved = (await db.get_effect(key, conn=conn)).result or {}
        await db.complete_effect(
            conn,
            execution_key=key,
            result={**saved, "outcomes": sorted(said.values()), "stopped": answer.stopped},
        )
        if answer.stopped in STOPS:
            await requests.pause(conn, member, answer.stopped)
    more = answer.stopped is None and len(claimed) == WITHDRAWALS_PER_READ
    return {"withdrawn": counts["withdrawn"], "more": more}
