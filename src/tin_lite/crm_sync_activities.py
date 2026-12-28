"""Activities for `people.crm_sync`: read the mapped Attio lists into People, hand Tin's leads
over to the list the project names, then report counts."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import crm_handover, crm_sync
from tin_lite.attio_connection import can_write
from tin_lite.failures import failure_projection, split_failure_input
from tin_lite.organic_audit_publication import publish_artifacts
from tin_lite.product_urls import dashboard_url
from tin_lite.workflow_inputs import WorkflowInputError

KEY = crm_sync.KEY
STEPS = 3
FALLBACK = "Tin couldn't finish reading your Attio lists. Starting it again picks them up."
PATHS = {"sync.md": crm_sync.REPORT}
LIMITS = {"sync.md": 64_000}


def _heartbeat(detail) -> None:
    if activity.in_activity():
        activity.heartbeat(detail)


class CrmSyncActivities:
    def __init__(self, *, database, storage, integrations):
        self.db, self.storage, self.integrations = database, storage, integrations

    async def _active(self, run_id, *, conn=None):
        run = await self.db.get_run(UUID(str(run_id)), conn=conn)
        if not run or run.executor != KEY or run.status.value not in {"pending", "running"}:
            raise ApplicationError("This sync is no longer active.", non_retryable=True)
        return run

    async def _progress(self, run, step: str, current: int, summary: str) -> None:
        await self.db.project_run_progress(
            run_id=run.id, mode="steps", step=step, current=current, total=STEPS, summary=summary
        )
        _heartbeat({"step": step})

    async def _mapping(self, project) -> crm_sync.Mapping:
        repo = await self.storage.get_repo(project.state_repo_id)
        revision = await self.storage.head_sha(repo, project.canonical_branch)
        raw = None
        if revision:
            raw = await self.storage.read_canonical_artifact_if_exists(
                repo_id=project.state_repo_id, commit_sha=revision, path=crm_sync.PATH
            )
        if not raw:
            raise WorkflowInputError(
                f"Add {crm_sync.PATH} to this project's files to say which Attio lists Tin reads"
            )
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        return crm_sync.load_mapping(text)

    @activity.defn(name="crm_sync_run")
    async def run(self, run_id: str) -> dict:
        """Read the mapped lists and keep People in step. Returns counts only."""

        run = await self._active(run_id)
        await self.db.mark_run_running(run.id)
        project = await self.db.get_project(run.project_id)
        mapping = await self._mapping(project)
        await self._progress(run, "read", 1, "Reading your mapped Attio lists")
        client = await self.integrations.attio.client(run.project_id)
        plan = await crm_sync.plan_attio(mapping, client)
        await self._progress(
            run, "write", 2, f"Writing {len(plan.people):,} people from Attio into Leads"
        )
        connection = await self.integrations.attio.connection(run.project_id)
        member = run.started_by_clerk_user_id or connection.connected_by_clerk_user_id or KEY
        # People writes take their own per-project lock (people_records.upsert_person); one
        # transaction keeps a retried activity from leaving half a sync's tags behind.
        async with self.db.pool.acquire() as conn, conn.transaction():
            counts = await crm_sync.apply(conn, run.project_id, member, plan, heartbeat=_heartbeat)
        if mapping.handover:
            counts["handover"] = await self._hand_over(run, mapping, plan, client, connection)
        # Fixed here, not at publication, so a retried publication writes the same report.
        counts["synced_at"] = datetime.now(UTC).isoformat()
        return counts

    async def _hand_over(self, run, mapping, plan, client, connection) -> dict:
        """Add open leads to the handover list. A missing grant is a recorded outcome, not a
        failed sync: the read half already did its work."""

        if not can_write(connection):
            return {"off": crm_handover.NO_GRANT}
        app_url = dashboard_url(self.integrations._settings)
        async with self.db.pool.acquire() as conn:
            items = await crm_handover.collect(conn, run.project_id, app_url=app_url)
        done, refused = await crm_handover.push(
            client, mapping.handover, plan, items, heartbeat=_heartbeat
        )
        async with self.db.pool.acquire() as conn, conn.transaction():
            handed = await crm_handover.mark(conn, run.project_id, run.id, done)
        return {"handed": handed, "refused": refused}

    @activity.defn(name="crm_sync_publish")
    async def publish(self, control: dict) -> None:
        """crm/sync.md and the run's one line."""

        run = await self._active(control["run_id"])
        await self._progress(run, "publish", 3, "Writing the sync report")
        project = await self.db.get_project(run.project_id)
        counts = control.get("counts") or {}
        key = f"{run.id}:crm_sync:files"
        report = crm_sync.report(counts, run_id=run.id).encode()
        async with self.db.effect_lock(key, KEY) as (conn, receipt):
            if receipt and receipt.status == "completed":
                publication = receipt.result
            else:
                if receipt is None:
                    await self.db.start_effect(conn, execution_key=key, operation=KEY)
                async with self.db.project_state_lock(conn, project.id):

                    async def save_intent(value):
                        await self.db.save_publication_intent(conn, execution_key=key, intent=value)

                    async def validate_active():
                        await self._active(run.id, conn=conn)

                    revision = await publish_artifacts(
                        storage=self.storage,
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        documents={crm_sync.REPORT: report},
                        paths=PATHS,
                        limits=LIMITS,
                        message=f"{KEY} {run.id} [{key}]",
                        intent=(receipt.result or {}).get("publication") if receipt else None,
                        save_intent=save_intent,
                        validate_active=validate_active,
                        replaceable=frozenset(PATHS.values()),
                    )
                publication = {
                    "canonical_commit_sha": revision,
                    "summary": crm_sync.summary(counts),
                    "at": datetime.now(UTC).isoformat(),
                }
                await self.db.complete_effect(conn, execution_key=key, result=publication)
        projection = f"{run.id}:crm_sync:projection"
        async with self.db.effect_lock(projection, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return
            await self.db.start_effect(conn, execution_key=projection, operation=KEY)
            sha = publication["canonical_commit_sha"]
            await self.db._complete_readonly_report_projection(
                conn,
                execution_key=projection,
                run_id=run.id,
                canonical_commit_sha=sha,
                artifact_path=crm_sync.REPORT,
                artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{crm_sync.REPORT}",
                summary=publication["summary"],
                workflow_key=KEY,
            )

    @activity.defn(name="crm_sync_failure")
    async def failure(self, argument: str | dict) -> None:
        run_id, passed = split_failure_input(argument)
        run = await self.db.get_run(UUID(str(run_id)))
        if not run or run.executor != KEY:
            return
        await self.db.project_failure(run_id=run.id, **failure_projection(passed, FALLBACK))
