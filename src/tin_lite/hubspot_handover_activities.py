"""Activities for `people.hubspot_handover`: match Tin's open leads in HubSpot, add them when
the run sends, then report."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import crm_handover
from tin_lite import hubspot_handover as handover
from tin_lite.connection_collection_connection import linkedin_accounts
from tin_lite.crm_report import publish_report
from tin_lite.failures import failure_projection, split_failure_input
from tin_lite.product_urls import dashboard_url
from tin_lite.workflow_inputs import WorkflowInputError

KEY = handover.KEY
FALLBACK = "Tin couldn't finish handing your leads over to HubSpot. Starting it again carries on."


def _heartbeat(detail) -> None:
    if activity.in_activity():
        activity.heartbeat(detail)


class HubSpotHandoverActivities:
    def __init__(self, *, database, storage, integrations):
        self.db, self.storage, self.integrations = database, storage, integrations

    async def _active(self, run_id, *, conn=None):
        run = await self.db.get_run(UUID(str(run_id)), conn=conn)
        if not run or run.executor != KEY or run.status.value not in {"pending", "running"}:
            raise ApplicationError("This handover is no longer active.", non_retryable=True)
        return run

    async def _rules(self, project) -> handover.Rules:
        repo = await self.storage.get_repo(project.state_repo_id)
        revision = await self.storage.head_sha(repo, project.canonical_branch)
        raw = None
        if revision:
            raw = await self.storage.read_canonical_artifact_if_exists(
                repo_id=project.state_repo_id, commit_sha=revision, path=handover.PATH
            )
        if not raw:
            raise WorkflowInputError(
                f"Add {handover.PATH} to this project's files to say who owns the leads in HubSpot"
            )
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        return handover.load_rules(text)

    @activity.defn(name="hubspot_handover_run")
    async def run(self, run_id: str) -> dict:
        """Match and, when sending, add every open lead. Keeps the report on a receipt, so a
        retried publication writes the same file, and returns counts only."""

        run = await self._active(run_id)
        await self.db.mark_run_running(run.id)
        saved = await self.db.get_effect(self._receipt(run.id))
        if saved is not None and saved.status == "completed":
            return saved.result["counts"]
        project = await self.db.get_project(run.project_id)
        send = (run.input or {}).get("mode") == handover.SEND
        rules = await self._rules(project)
        connection = await self.integrations.hubspot.connection(run.project_id)
        client = await self.integrations.hubspot.client(run.project_id)
        await self.db.project_run_progress(
            run_id=run.id,
            mode="steps",
            step="handover",
            current=1,
            total=2,
            summary="Adding your leads to HubSpot" if send else "Matching your leads in HubSpot",
        )
        app_url = dashboard_url(self.integrations._settings)
        async with self.db.pool.acquire() as conn:
            items = await crm_handover.gather(conn, run.project_id, app_url=app_url)
        accounts = {
            item["account"]: item["linkedin"]
            for item in await linkedin_accounts(self.db, run.project_id, "")
        }

        async def done(lead_id: UUID) -> None:
            # One lead at a time, so a run that stops leaves the two systems agreeing.
            await self._active(run.id)
            async with self.db.pool.acquire() as conn, conn.transaction():
                await crm_handover.mark(conn, run.project_id, run.id, [lead_id], crm="HubSpot")

        rows = await handover.hand_over(
            client,
            rules,
            items,
            accounts=accounts,
            send=send,
            done=done,
            heartbeat=_heartbeat,
        )
        counts = handover.counts_of(rows, send=send)
        if send:
            # Counted in Tin, so leads an earlier attempt of this run added are in the total.
            counts["handed"] = await self.db.pool.fetchval(
                "SELECT count(*) FROM records WHERE project_id = $1 AND lead_status = "
                "'handed_over' AND status_set_by_kind = 'run' AND status_set_by = $2",
                run.project_id,
                str(run.id),
            )
        report = handover.report(
            counts,
            rows,
            run_id=run.id,
            portal=connection.external_account_id,
            at=datetime.now(UTC).isoformat(),
        )
        key = self._receipt(run.id)
        async with self.db.effect_lock(key, KEY) as (conn, receipt):
            if receipt is None:
                await self.db.start_effect(conn, execution_key=key, operation=KEY)
            await self.db.complete_effect(
                conn, execution_key=key, result={"counts": counts, "report": report}
            )
        return counts

    @staticmethod
    def _receipt(run_id) -> str:
        return f"{run_id}:hubspot_handover:report"

    @activity.defn(name="hubspot_handover_publish")
    async def publish(self, run_id: str) -> None:
        """crm/handover.md and the run's one line."""

        run = await self._active(run_id)
        saved = await self.db.get_effect(self._receipt(run.id))
        await publish_report(
            self.db,
            self.storage,
            run,
            key=KEY,
            prefix="hubspot_handover",
            path=handover.REPORT,
            report=saved.result["report"],
            summary=handover.summary(saved.result["counts"]),
            validate=self._active,
        )

    @activity.defn(name="hubspot_handover_failure")
    async def failure(self, argument: str | dict) -> None:
        run_id, passed = split_failure_input(argument)
        run = await self.db.get_run(UUID(str(run_id)))
        if not run or run.executor != KEY:
            return
        await self.db.project_failure(run_id=run.id, **failure_projection(passed, FALLBACK))
