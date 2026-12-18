"""Activities for `outreach.linkedin_campaign`.

The top-up queues requests in Postgres and hands them to the member's sending run; it calls no
sandbox. Who accepted is the read the member's LinkedIn reads share, in the LinkedIn sandbox
under its receipt. Who replied comes from the member's inbox, read like `social.linkedin_inbox`
reads it (the same sandbox reads and Postgres tables) but only into the campaign people's own
threads; a read LinkedIn refuses leaves the replies as of the last read and never fails the
run. The report is written to project Files under its own receipt. Temporal sees counts and
Tin's own sentences only.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

from temporalio import activity

from tin_lite import campaigns, run_summaries
from tin_lite import linkedin_campaign as campaign
from tin_lite import linkedin_requests as requests
from tin_lite import people_records as records
from tin_lite.connection_collection import account_of
from tin_lite.linkedin_inbox_activities import LinkedInInboxActivities
from tin_lite.organic_audit_publication import publish_artifacts

STEPS = 4
# The steps of a run over campaign rows (campaign_run_activities).
ROW_STEPS = 6
FALLBACK = "Tin couldn't finish today's LinkedIn campaign run. Try again later."


class LinkedInCampaignActivities(LinkedInInboxActivities):
    key = campaign.KEY
    prefix = "campaign"
    fallback = FALLBACK

    def _tag(self, run) -> str:
        return records.clean_tag((run.input or {}).get("tag"))

    def _campaign(self, run) -> UUID:
        return campaign.campaign_of(run, account_of(run), self._tag(run))

    @activity.defn(name="linkedin_campaign_prepare")
    async def campaign_prepare(self, run_id: str) -> dict:
        """Start the run over the account's campaign rows. A run saved before 2.0.0 names a
        People tag: its campaign row is made here if it isn't there yet, with the tag as where
        its people come from and the note as its connection request, and is then run like every
        other row of the account's."""

        run = await self._active(run_id)
        # The account's saved session: a run that can't reach it stops here, before queueing.
        await self._session(run)
        await self.db.mark_run_running(run.id)
        sender = account_of(run)
        async with self.db.pool.acquire() as conn:
            if (run.input or {}).get("tag"):
                await campaigns.adopt(
                    conn,
                    run.project_id,
                    self._campaign(run),
                    tag=self._tag(run),
                    member=sender,
                    note=(run.input or {}).get("note") or None,
                )
            # The sender's other saved tag campaigns too: this run goes over all their rows,
            # so a second saved run of theirs can be archived without losing its campaign.
            for saved in await campaign.saved_tags(conn, run.project_id, sender):
                await campaigns.adopt(
                    conn,
                    run.project_id,
                    saved["id"],
                    tag=records.clean_tag(saved["tag"]),
                    member=sender,
                    note=saved["note"],
                )
        await self._progress(run.id, "enroll", 0, ROW_STEPS, "Choosing who joins which campaign")
        return {"rows": True, "project_id": str(run.project_id)}

    @activity.defn(name="linkedin_campaign_top_up")
    async def campaign_top_up(self, run_id: str) -> dict:
        """Queue a day of requests to the tag's people on the account's LinkedIn. A retry
        repeats the same batch."""

        from tin_lite.linkedin_requests_service import ConnectionRequests

        run = await self._active(run_id)
        runtime = SimpleNamespace(
            database=self.db,
            storage=self.storage,
            integrations=self.integrations,
            temporal=self.temporal,
        )
        answer = await ConnectionRequests(runtime, self.settings).campaign(
            run.project_id,
            account_of(run),
            campaign_id=self._campaign(run),
            tag=self._tag(run),
            note=(run.input or {}).get("note") or None,
            request_id=uuid5(NAMESPACE_URL, f"tin:linkedin-campaign:{run.id}"),
        )
        # The Campaigns view lists this campaign and who it asked.
        async with self.db.pool.acquire() as conn:
            await campaigns.adopt(
                conn,
                run.project_id,
                self._campaign(run),
                tag=self._tag(run),
                member=account_of(run),
            )
        return {"queued": answer["queued"], "refused": answer.get("refused")}

    @activity.defn(name="linkedin_campaign_accepted")
    async def campaign_accepted(self, run_id: str) -> dict:
        run = await self._active(run_id)
        await self._progress(run.id, "accepted", 1, STEPS, "Reading who accepted")
        return await self._accepted(run_id)

    async def _reply_since(self, run) -> datetime | None:
        """Where the run's inbox read starts, kept in a receipt so every read of the run uses
        the same window; None while nothing went out."""

        key = f"{run.id}:{self.prefix}:replies:window"
        async with self.db.effect_lock(key, self.key) as (conn, receipt):
            if receipt and receipt.status == "completed":
                since = (receipt.result or {}).get("since")
                return datetime.fromisoformat(since) if since else None
            if receipt is None:
                await self.db.start_effect(conn, execution_key=key, operation=self.key)
            anchor = run.created_at if run.created_at.tzinfo else run.created_at.replace(tzinfo=UTC)
            since = await campaign.reply_since(conn, run.project_id, self._campaign(run), anchor)
            await self.db.complete_effect(
                conn, execution_key=key, result={"since": since.isoformat() if since else None}
            )
        return since

    async def _need_messages(self, conn, run, since: datetime) -> list[str]:
        return await campaign.reply_threads(
            conn, run.project_id, account_of(run), self._campaign(run), since
        )

    async def _messages_left(self, conn, run, since: datetime) -> bool:
        return await campaign.reply_threads_left(
            conn, run.project_id, account_of(run), self._campaign(run), since
        )

    @activity.defn(name="linkedin_campaign_conversations")
    async def campaign_conversations(self, control: dict) -> dict:
        """One read of the member's inbox conversations active in the reply window, from where
        the last read stopped. Nothing is read while no request has gone out."""

        run = await self._active(control["run_id"])
        index = int(control["read"])
        if index == 0:
            await self._progress(run.id, "replies", 2, STEPS, "Reading who replied")
        since = await self._reply_since(run)
        if since is None:
            return {"outcome": "nothing", "reason": None, "conversations": 0, "more": False}
        return await self._conversations_read(run, index, since, strict=False)

    @activity.defn(name="linkedin_campaign_messages")
    async def campaign_messages(self, control: dict) -> dict:
        """One read of the messages in the next campaign people's threads with new activity."""

        run = await self._active(control["run_id"])
        since = await self._reply_since(run)
        if since is None:
            return {"outcome": "read", "reason": None, "messages": 0, "more": False}
        return await self._messages_read(run, int(control["read"]), since)

    @activity.defn(name="linkedin_campaign_publish")
    async def campaign_publish(self, control: dict) -> None:
        run = await self._active(control["run_id"])
        notes = dict(control["notes"])
        tag = self._tag(run)
        campaign_id = self._campaign(run)
        path = campaign.report_path(tag, campaign_id)
        await self._progress(run.id, "publish", 3, STEPS, "Writing the campaign's numbers")
        project = await self.db.get_project(run.project_id)
        key = f"{run.id}:campaign:files"
        async with self.db.effect_lock(key, self.key) as (conn, receipt):
            if receipt and receipt.status == "completed":
                publication = receipt.result
            else:
                async with self.db.project_state_lock(conn, project.id):
                    saved = (receipt.result or {}) if receipt else {}
                    documents = saved.get("documents")
                    headline = saved.get("headline")
                    brief = saved.get("run_summary")
                    intent = saved.get("publication")
                    if not isinstance(documents, dict):
                        if receipt is None:
                            await self.db.start_effect(conn, execution_key=key, operation=self.key)
                        zone = ZoneInfo(await requests.founder_timezone(conn, run.project_id))
                        found = await campaign.results(
                            conn, run.project_id, campaign_id, tag, account_of(run)
                        )
                        now = datetime.now(UTC)
                        text = campaign.render(tag, found, notes=notes, now=now, zone=zone)
                        documents = {path: text}
                        headline = campaign.headline(
                            campaign.counts(found["requests"]), found["tagged"], found["left"]
                        )
                        brief = run_summaries.parse(
                            campaign.summary(tag, found, notes=notes, zone=zone, now=now)
                        )
                        await self.db.save_effect_progress(
                            conn,
                            execution_key=key,
                            result={
                                "documents": documents,
                                "headline": headline,
                                "run_summary": brief,
                            },
                        )
                        intent = None

                    async def save_intent(value):
                        await self.db.save_publication_intent(conn, execution_key=key, intent=value)

                    async def validate_active():
                        await self._active(run.id, conn=conn)

                    revision = await publish_artifacts(
                        storage=self.storage,
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        documents={name: text.encode() for name, text in documents.items()},
                        paths={"report": path},
                        limits={"report": campaign.REPORT_LIMIT},
                        message=f"{self.key} {run.id} [{key}]",
                        intent=intent,
                        save_intent=save_intent,
                        validate_active=validate_active,
                        # The campaign's report: each run replaces the last one.
                        replaceable=frozenset({path}),
                    )
                publication = {
                    "canonical_commit_sha": revision,
                    "artifact_path": path,
                    "headline": headline,
                    "run_summary": brief,
                }
                await self.db.complete_effect(conn, execution_key=key, result=publication)
        projection = f"{run.id}:campaign:projection"
        async with self.db.effect_lock(projection, self.key) as (conn, saved):
            if saved and saved.status == "completed":
                return
            await self.db.start_effect(conn, execution_key=projection, operation=self.key)
            sha, artifact = publication["canonical_commit_sha"], publication["artifact_path"]
            summary = campaign.sentence(tag, {**notes, "headline": publication.get("headline")})
            await self.db._complete_readonly_report_projection(
                conn,
                execution_key=projection,
                run_id=run.id,
                canonical_commit_sha=sha,
                artifact_path=artifact,
                artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{artifact}",
                summary=summary.strip(),
                workflow_key=self.key,
                run_summary=publication.get("run_summary"),
            )

    @activity.defn(name="linkedin_campaign_failure")
    async def campaign_failure(self, argument: str | dict) -> None:
        from tin_lite import linkedin_messages_store as messages
        from tin_lite.failures import split_failure_input

        run_id, _passed = split_failure_input(argument)
        # Nothing still waiting goes once the run has failed.
        async with self.db.pool.acquire() as conn:
            await messages.lapse(conn, UUID(str(run_id)))
        await self._failure(argument)
