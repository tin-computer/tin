"""A member's connection requests, for HTTP, MCP and their LinkedIn reads alike (#450).

A member sees only requests their own LinkedIn would send; turning sending on takes their own
tick of the consent box, so it happens on the LinkedIn card, never over MCP. The people a
member's LinkedIn read finds who fit, and the people they choose in People, go to the member's
`social.linkedin_requests` run on the project, which sends their requests in one line; a new
run starts when none still has requests waiting.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from tin_lite import linkedin_requests as requests
from tin_lite.connection_collection import PROVIDER
from tin_lite.connection_collection_connection import permission

logger = logging.getLogger(__name__)

CONSENT_TEXT = (
    "Send connection requests from my LinkedIn to people who fit my ICP and engaged with my "
    "posts or viewed my profile, and to anyone I choose. A few each weekday, stopping at "
    "LinkedIn's first warning. I can turn it off anytime."
)


class RequestsRefused(Exception):
    """A request Tin refuses, with its status and the sentence the member reads."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


STATUS = {
    "not_found": 404,
    "conflict": 409,
    "sending_off": 409,
    "consent_required": 422,
    "invalid": 422,
}


def _refused(error: requests.RequestError) -> RequestsRefused:
    return RequestsRefused(STATUS.get(error.code, 422), error.message)


class ConnectionRequests:
    def __init__(self, runtime, settings):
        self.runtime, self.settings = runtime, settings
        self.db = runtime.database

    async def _project(self, project_id: UUID, member: str):
        if not await self.db.has_project_access(project_id=project_id, clerk_user_id=member):
            raise RequestsRefused(404, "project not found")
        project = await self.db.get_project(project_id)
        if project is None:
            raise RequestsRefused(404, "project not found")
        return project

    async def _reading(self, project_id: UUID, member: str) -> str | None:
        """How the member's own LinkedIn reading runs: "cloud", "browser" or None. Sending uses
        the session cloud reading saves, so it needs cloud."""

        configuration = await self.db.pool.fetchval(
            """SELECT configuration FROM integration_connections
               WHERE project_id = $1 AND provider_key = $2 AND status = 'connected'
                 AND connected_by_clerk_user_id = $3""",
            project_id,
            PROVIDER,
            member,
        )
        if configuration is None:
            return None
        return (
            "browser"
            if permission(configuration).get("mode", "local_only") == "local_only"
            else "cloud"
        )

    async def state(self, project_id: UUID, member: str) -> dict[str, Any]:
        """The member's sending and this week's numbers."""

        await self._project(project_id, member)
        now = datetime.now(UTC)
        async with self.db.pool.acquire() as conn:
            sending = await requests.sending(conn, project_id, member)
            week = await requests.week(conn, project_id, member, now)
            # When one more request, chosen now in People, would go.
            next_open = (await requests.plan(conn, project_id, member, ["next"], now) or [None])[0]
        # Every project offers sending; the API keeps `offered` for the dashboard.
        offered = True
        reading = await self._reading(project_id, member)
        on = sending["on"] or (not sending["set"] and reading == "cloud")
        return {
            "offered": offered,
            "reading": reading == "cloud",
            "browser_only": reading == "browser",
            "sending": {
                "on": on,
                **{
                    key: sending[key]
                    for key in (
                        "paused",
                        "held",
                        "paused_reason",
                        "paused_until",
                        "daily_cap",
                        "weekly_cap",
                        "start_minute",
                        "end_minute",
                        "timezone",
                    )
                },
            },
            "pause_text": requests.PAUSES.get(sending["paused_reason"] or "")
            if sending["paused_reason"] != "limit"
            else "LinkedIn's weekly limit for invitations",
            "consent": {"version": requests.CONSENT_VERSION, "text": CONSENT_TEXT},
            "week": week,
            "next_open": next_open if on else None,
        }

    async def set_sending(
        self,
        project_id: UUID,
        member: str,
        *,
        enabled_: bool,
        consent_version: int | None = None,
        limits: dict[str, int] | None = None,
    ) -> dict[str, Any]:
        await self._project(project_id, member)
        if enabled_ and await self._reading(project_id, member) != "cloud":
            raise RequestsRefused(409, "Turn on cloud reading on the LinkedIn card first.")
        try:
            async with self.db.pool.acquire() as conn:
                await requests.set_sending(
                    conn,
                    project_id,
                    member,
                    enabled=enabled_,
                    consent_version=consent_version,
                    limits=limits,
                )
        except requests.RequestError as error:
            raise _refused(error) from None
        return await self.state(project_id, member)

    async def _refusal(self, error, project_id: UUID, member: str) -> RequestsRefused:
        """Sending is off only for a member who turned it off or reads in this browser only;
        the second needs cloud reading, not the switch."""

        if error.code == "sending_off" and await self._reading(project_id, member) != "cloud":
            return RequestsRefused(409, "Turn on cloud reading on the LinkedIn card first.")
        return _refused(error)

    async def _on_by_default(self, project_id: UUID, member: str) -> None:
        """Sending is on for a member who never set it, once their LinkedIn reading runs in the
        cloud. Their first requests record it, so a pause at LinkedIn's first warning has a
        setting to hold; a member who turned sending off stays off."""

        async with self.db.pool.acquire() as conn:
            if (await requests.sending(conn, project_id, member))["set"]:
                return
        if await self._reading(project_id, member) != "cloud":
            return
        async with self.db.pool.acquire() as conn:
            await requests.set_sending(
                conn, project_id, member, enabled=True, consent_version=requests.CONSENT_VERSION
            )

    async def resume(self, project_id: UUID, member: str) -> dict[str, Any]:
        await self._project(project_id, member)
        async with self.db.pool.acquire() as conn:
            await requests.resume(conn, project_id, member)
        return await self.state(project_id, member)

    async def queue(self, project_id: UUID, member: str, *, run_id: UUID) -> dict[str, Any]:
        """Queue requests from the member to the people their LinkedIn read found who fit, and
        hand them to the member's sending run. Nothing is queued while sending is off; if the run
        can't start, nobody stays queued and the next read tries again. A sending run is never a
        schedule's occurrence, so it starts as the member's own, whatever started the read."""

        async with self.db.pool.acquire() as conn:
            sending = await requests.sending(conn, project_id, member)
        if not sending["on"] and (
            sending["set"] or await self._reading(project_id, member) != "cloud"
        ):
            return {"queued": 0}
        async with self.db.pool.acquire() as conn:
            queued = await requests.queue(conn, project_id, member, run_id=run_id)
        if queued is None:
            return {"queued": 0}
        await self._on_by_default(project_id, member)
        batch_id = queued["batch_id"]
        try:
            await self._sending(project_id, batch_id, member, "manual", None)
        except RequestsRefused as refused:
            await self._unpick(project_id, batch_id)
            return {"queued": 0, "refused": refused.message}
        except Exception:
            logger.exception("connection requests: the sending run did not start")
            await self._unpick(project_id, batch_id)
            return {
                "queued": 0,
                "refused": "Tin couldn't start sending; the next read tries again.",
            }
        return {"queued": queued["queued"]}

    async def ask(
        self, project_id: UUID, member: str, people: list[UUID], *, request_id: UUID
    ) -> dict[str, Any]:
        """Queue requests from the member to the people a visitor alert names (rb2b_alerts)
        and hand them to the member's sending run, under the same rules as their reads' own:
        nothing is queued while their sending is off, and if the run can't start nobody stays
        queued. The same request ID repeats the same batch."""

        if not await self._may_queue(project_id, member):
            return {"queued": 0}
        async with self.db.pool.acquire() as conn:
            asked = await requests.ask(conn, project_id, member, people, request_id=request_id)
        return await self._hand_over(project_id, member, asked)

    async def campaign(
        self,
        project_id: UUID,
        member: str,
        *,
        campaign_id: UUID,
        tag: str,
        note: str | None,
        request_id: UUID,
    ) -> dict[str, Any]:
        """Top up a LinkedIn campaign (outreach.linkedin_campaign) on the member's LinkedIn and
        hand the batch to their sending run, under the same rules as a visitor alert's: nothing
        is queued while the member turned their sending off, and if the run can't start nobody
        stays queued. A teammate may run the campaign on the member's account; the member's own
        switch still decides. The same request ID repeats the same batch."""

        if not await self._may_queue(project_id, member):
            return {"queued": 0}
        async with self.db.pool.acquire() as conn:
            batch = await requests.campaign_batch(
                conn,
                project_id,
                member,
                campaign_id=campaign_id,
                tag=tag,
                note=note,
                request_id=request_id,
                now=datetime.now(UTC),
            )
        return await self._hand_over(project_id, member, batch)

    async def sequence(
        self,
        project_id: UUID,
        member: str,
        *,
        campaign_id: UUID,
        people: list[UUID],
        notes: dict[UUID, str | None],
        request_id: UUID,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Queue a campaign's connection requests (outreach.linkedin_campaign) to these enrolled leads
        on its sender's LinkedIn and hand them to the sender's sending run, under a tag
        campaign's rules (`campaign`): the sender's own switch decides, and if the run can't
        start nobody stays queued."""

        if not people or not await self._may_queue(project_id, member):
            return {"queued": 0}
        async with self.db.pool.acquire() as conn:
            batch = await requests.sequence_batch(
                conn,
                project_id,
                member,
                campaign_id=campaign_id,
                people=people,
                notes=notes,
                request_id=request_id,
                now=datetime.now(UTC),
                limit=limit,
            )
        return await self._hand_over(project_id, member, batch)

    async def _may_queue(self, project_id: UUID, member: str) -> bool:
        """Whether Tin may queue requests on the member's LinkedIn without their own choice in
        People: their sending is on, or they never set it and their reading runs in the cloud
        (it turns on with the first requests)."""

        async with self.db.pool.acquire() as conn:
            sending = await requests.sending(conn, project_id, member)
        return sending["on"] or (
            not sending["set"] and await self._reading(project_id, member) == "cloud"
        )

    async def _hand_over(self, project_id: UUID, member: str, queued: dict | None) -> dict:
        """Give a queued batch to the member's sending run; if the run can't start, the batch
        goes and nobody stays queued."""

        if queued is None:
            return {"queued": 0}
        await self._on_by_default(project_id, member)
        batch_id = queued["batch_id"]
        try:
            await self._sending(project_id, batch_id, member, "manual", None)
        except RequestsRefused as refused:
            await self._unpick(project_id, batch_id)
            return {"queued": 0, "refused": refused.message}
        except Exception:
            logger.exception("connection requests: the sending run did not start")
            await self._unpick(project_id, batch_id)
            return {"queued": 0, "refused": "Tin couldn't start sending."}
        return {"queued": queued["queued"]}

    async def send(
        self,
        project_id: UUID,
        member: str,
        *,
        request_id: UUID,
        people: list[UUID],
        trigger_source: str = "manual",
        oauth_client_id: str | None = None,
    ) -> dict[str, Any]:
        """Queue requests to the people the member chose in People and start sending them.
        If sending can't start, nothing stays queued."""

        await self._project(project_id, member)
        await self._on_by_default(project_id, member)
        try:
            async with self.db.pool.acquire() as conn:
                picked = await requests.pick(
                    conn, project_id, member, people, request_id=request_id
                )
        except requests.RequestError as error:
            raise await self._refusal(error, project_id, member) from None
        batch_id = picked["batch_id"]
        try:
            await self._sending(project_id, batch_id, member, trigger_source, oauth_client_id)
        except RequestsRefused:
            await self._unpick(project_id, batch_id)
            raise
        except Exception:
            logger.exception("connection requests: the sending run did not start")
            await self._unpick(project_id, batch_id)
            raise RequestsRefused(
                503, "Tin couldn't start sending, so nothing was queued. Try again shortly."
            ) from None
        async with self.db.pool.acquire() as conn:
            ids = [
                row["id"]
                for row in await conn.fetch(
                    "SELECT id FROM linkedin_requests WHERE batch_id = $1 ORDER BY queued_at, id",
                    batch_id,
                )
            ]
            slots = await requests.plan(conn, project_id, member, ids, datetime.now(UTC))
        return {
            **picked,
            "first_send": slots[0] if slots else None,
            "last_send": slots[-1] if slots else None,
        }

    async def cancel(self, project_id: UUID, member: str, person_id: UUID) -> dict[str, Any]:
        """Take the member's request to this person out of the queue before it goes."""

        await self._project(project_id, member)
        try:
            async with self.db.pool.acquire() as conn:
                cancelled = await requests.cancel(conn, project_id, member, person_id)
        except requests.RequestError as error:
            raise _refused(error) from None
        return {"cancelled": cancelled}

    async def _unpick(self, project_id: UUID, batch_id: UUID) -> None:
        if await self.db.get_run_by_start_key(
            project_id=project_id, start_idempotency_key=f"linkedin-requests:{batch_id}"
        ):
            return
        async with self.db.pool.acquire() as conn, conn.transaction():
            await requests.unpick(conn, batch_id)

    async def _sending(self, project_id, batch_id, member, trigger_source, oauth_client_id):
        """The run that sends the batch: the member's run on the project that still has
        requests waiting, or a new one, recorded on the batch before the member's line is
        unlocked."""

        async with self.db.pool.acquire() as conn, conn.transaction():
            run_id = await requests.sending_run(conn, batch_id)
            if run_id is None:
                run_id = await self._start(
                    project_id, batch_id, member, trigger_source, oauth_client_id
                )
                await conn.execute(
                    "UPDATE linkedin_request_batches SET send_run_id = $2 WHERE id = $1",
                    batch_id,
                    run_id,
                )
        return run_id

    async def _start(self, project_id, batch_id, member, trigger_source, oauth_client_id):
        from tin_lite.run_service import start_workflow_run

        workflow = await self.db.get_workflow(requests.WORKFLOW_ID)
        if workflow is None:
            raise RequestsRefused(503, "Sending isn't available right now. Try again later.")
        from tin_lite.billing_contracts import BillingError
        from tin_lite.failures import public_error_text
        from tin_lite.integrations import IntegrationError
        from tin_lite.run_service import WorkflowExecutorUnavailableError
        from tin_lite.workflow_inputs import WorkflowInputError

        try:
            run = await start_workflow_run(
                runtime=self.runtime,
                settings=self.settings,
                workflow=workflow,
                project_id=project_id,
                started_by_clerk_user_id=member,
                start_idempotency_key=f"linkedin-requests:{batch_id}",
                input_payload={"batch_id": str(batch_id)},
                trigger_source=trigger_source,
                started_by_oauth_client_id=oauth_client_id,
                _linkedin_requests=True,
            )
        except (
            BillingError,
            IntegrationError,
            WorkflowExecutorUnavailableError,
            WorkflowInputError,
        ) as exc:
            raise RequestsRefused(
                409, public_error_text(exc, "Tin couldn't start sending. Try again shortly.")
            ) from None
        return run.id
