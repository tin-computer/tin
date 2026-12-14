"""Activities for `social.linkedin_inbox`.

Reads run in the LinkedIn sandbox with the member's saved session, each under an effect
receipt, as for the feed: a read's answer stays in its receipt only until its conversations or
messages are written to Postgres, then the receipt keeps counts and the next cursor. An
interrupted read is never silently bought again. Temporal sees read numbers, counts and the
run's pinned window start.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from temporalio import activity

from tin_lite import linkedin_inbox_store as store
from tin_lite.connection_collection import account_of
from tin_lite.linkedin_cloud import ENGAGEMENT_OPERATION
from tin_lite.linkedin_connections_activities import LinkedInConnectionsActivities
from tin_lite.linkedin_engagers_activities import SAYS, STOPS, _heartbeat, refusal
from tin_lite.linkedin_inbox import (
    CONVERSATIONS_PAGES_PER_READ,
    ConversationsResult,
    MessagesResult,
)
from tin_lite.organic_audit_publication import publish_artifacts

STEPS = 3
# A message batch read that failed with one of these skips its conversations and goes on.
SKIPPED = frozenset({None, "cloud_failed", "unsupported_contract"})
FALLBACK = "Tin couldn't finish reading your LinkedIn inbox. Try again later."
# What a read hands Temporal: counts and flags, never conversations or message text.
RETURNED = (
    "outcome",
    "reason",
    "conversations",
    "new",
    "skipped",
    "pages",
    "synced",
    "failed",
    "messages",
    "more",
)


def _returned(result: dict) -> dict:
    return {name: result.get(name) for name in RETURNED}


class LinkedInInboxActivities(LinkedInConnectionsActivities):
    key = store.KEY
    prefix = "inbox"
    fallback = FALLBACK

    @activity.defn(name="linkedin_inbox_prepare")
    async def inbox_prepare(self, run_id: str) -> dict:
        run = await self._active(run_id)
        await self._session(run)
        days = store.options(run.input)
        anchor = run.created_at if run.created_at.tzinfo else run.created_at.replace(tzinfo=UTC)
        since = anchor - timedelta(days=days)
        await self.db.mark_run_running(run.id)
        await self._progress(
            run.id,
            "conversations",
            0,
            STEPS,
            f"Reading your LinkedIn inbox (last {days} days)",
        )
        return {"days": days, "since": since.isoformat()}

    @activity.defn(name="linkedin_inbox_conversations")
    async def inbox_conversations(self, control: dict) -> dict:
        """One read of up to five pages of conversations active since `since`, from where the
        last read stopped."""
        run = await self._active(control["run_id"])
        return await self._conversations_read(
            run, int(control["read"]), datetime.fromisoformat(control["since"]), strict=True
        )

    async def _conversations_read(self, run, index: int, since: datetime, *, strict: bool) -> dict:
        """One receipted read of conversations active since `since` into Postgres, under this
        workflow's receipts. A first read LinkedIn refuses fails a `strict` run; otherwise it
        comes back as stopped or unread."""
        since_ms = int(since.timestamp() * 1000)
        key = f"{run.id}:{self.prefix}:conversations:{index}"
        before_ms: int | None = None
        if index:
            previous = await self.db.get_effect(f"{run.id}:{self.prefix}:conversations:{index - 1}")
            saved = (previous.result or {}) if previous else {}
            before_ms = saved.get("next_before")
            if before_ms is None:
                return _returned(
                    {"outcome": "read", "conversations": 0, "new": 0, "pages": 0, "more": False}
                )
        parsed, reason = await self._read_beating(
            run,
            key,
            {
                "kind": "linkedin_inbox_conversations",
                "since_ms": since_ms,
                "before_ms": before_ms,
                "pages": CONVERSATIONS_PAGES_PER_READ,
            },
            ConversationsResult,
        )
        if reason == "done":
            return _returned(parsed)
        if reason:
            if index == 0 and strict:
                raise refusal(reason)
            outcome = "stopped" if reason in STOPS else "unread"
            return _returned({"outcome": outcome, "reason": reason, "conversations": 0, "new": 0})
        async with self.db.effect_lock(key, ENGAGEMENT_OPERATION) as (conn, _receipt):
            async with conn.transaction():
                counts = await store.record_conversations(
                    conn,
                    project_id=run.project_id,
                    run_id=run.id,
                    member=account_of(run),
                    conversations=[conv.model_dump() for conv in parsed.conversations],
                )
                more = parsed.next_before is not None
                result = {
                    "outcome": "read",
                    "reason": None,
                    **counts,
                    "skipped": parsed.skipped,
                    "pages": parsed.pages,
                    "more": more,
                    "next_before": parsed.next_before if more else None,
                }
                await self.db.complete_effect(conn, execution_key=key, result=result)
        _heartbeat({"conversations": index})
        return _returned(result)

    @activity.defn(name="linkedin_inbox_messages")
    async def inbox_messages(self, control: dict) -> dict:
        """Read recent messages for the next batch of conversations that are new or have new
        activity since they were last synced."""
        run = await self._active(control["run_id"])
        index = int(control["read"])
        since = datetime.fromisoformat(control["since"])
        if index == 0:
            await self._progress(
                run.id, "messages", 1, STEPS, "Reading messages in recent conversations"
            )
        return await self._messages_read(run, index, since)

    async def _need_messages(self, conn, run, since: datetime) -> list[str]:
        """The next conversations whose messages this workflow reads: every recent one."""
        return await store.need_messages(
            conn, project_id=run.project_id, member=account_of(run), since=since
        )

    async def _messages_left(self, conn, run, since: datetime) -> bool:
        return await store.messages_left(
            conn, project_id=run.project_id, member=account_of(run), since=since
        )

    async def _messages_read(self, run, index: int, since: datetime) -> dict:
        """One receipted read of the messages in the next conversations `_need_messages`
        picks, kept in Postgres under this workflow's receipts."""
        since_ms = int(since.timestamp() * 1000)
        member = account_of(run)
        key = f"{run.id}:{self.prefix}:messages:{index}"
        conversation_ids: list[str] = []
        if await self.db.get_effect(key) is None:
            async with self.db.pool.acquire() as conn:
                conversation_ids = await self._need_messages(conn, run, since)
            if not conversation_ids:
                return _returned(
                    {"outcome": "read", "synced": 0, "failed": 0, "messages": 0, "more": False}
                )
        parsed, reason = await self._read_beating(
            run,
            key,
            {
                "kind": "linkedin_inbox_messages",
                "conversation_ids": conversation_ids,
                "since_ms": since_ms,
            },
            MessagesResult,
        )
        if reason == "done":
            return _returned(parsed)
        if reason in STOPS:
            return _returned(
                {"outcome": "stopped", "reason": reason, "synced": 0, "failed": 0, "messages": 0}
            )
        if reason not in SKIPPED:
            return _returned(
                {"outcome": "unread", "reason": reason, "synced": 0, "failed": 0, "messages": 0}
            )
        if reason:
            skipped_key = f"{key}:skipped"
            async with self.db.effect_lock(skipped_key, self.key) as (conn, receipt):
                if receipt and receipt.status == "completed":
                    conv_ids = receipt.result["conversation_ids"]
                else:
                    async with conn.transaction():
                        if receipt is None:
                            await self.db.start_effect(
                                conn, execution_key=skipped_key, operation=self.key
                            )
                        conv_ids = conversation_ids or await self._need_messages(conn, run, since)
                        await store.record_messages(
                            conn,
                            project_id=run.project_id,
                            member=member,
                            since=since,
                            conversations=[{"id": cid, "unread": reason} for cid in conv_ids],
                        )
                        await self.db.complete_effect(
                            conn,
                            execution_key=skipped_key,
                            result={"conversation_ids": conv_ids},
                        )
                more = await self._messages_left(conn, run, since)
            return _returned(
                {
                    "outcome": "read",
                    "reason": reason,
                    "synced": 0,
                    "failed": len(conv_ids),
                    "messages": 0,
                    "more": more,
                }
            )
        async with self.db.effect_lock(key, ENGAGEMENT_OPERATION) as (conn, _receipt):
            async with conn.transaction():
                items = [item.model_dump() for item in parsed.conversations]
                synced, failed, stored = await store.record_messages(
                    conn,
                    project_id=run.project_id,
                    member=member,
                    since=since,
                    conversations=items,
                )
                more = await self._messages_left(conn, run, since)
                result = {
                    "outcome": "read",
                    "synced": synced,
                    "failed": failed,
                    "messages": stored,
                    "more": more,
                }
                await self.db.complete_effect(conn, execution_key=key, result=result)
        _heartbeat({"messages": index})
        return _returned(result)

    @activity.defn(name="linkedin_inbox_publish")
    async def inbox_publish(self, control: dict) -> None:
        run = await self._active(control["run_id"])
        notes = dict(control["notes"])
        days = int(control["days"])
        since = datetime.fromisoformat(control["since"])
        member = account_of(run)
        if notes.get("stopped"):
            notes["notice"] = SAYS.get(notes["stopped"], SAYS["access_denied"])
        await self._progress(run.id, "publish", 2, STEPS, "Writing the inbox to Files")
        project = await self.db.get_project(run.project_id)
        key = f"{run.id}:inbox:files"
        async with self.db.effect_lock(key, self.key) as (conn, receipt):
            if receipt and receipt.status == "completed":
                publication = receipt.result
            else:
                async with self.db.project_state_lock(conn, project.id):
                    saved = (receipt.result or {}) if receipt else {}
                    documents, named = saved.get("documents"), saved.get("paths")
                    intent = saved.get("publication")
                    if not isinstance(documents, dict) or not isinstance(named, dict):
                        if receipt is None:
                            await self.db.start_effect(conn, execution_key=key, operation=self.key)
                        now = datetime.now(UTC)
                        named = store.paths(run.id, now)
                        conversations = await store.inbox_conversations(
                            conn,
                            project_id=run.project_id,
                            member=member,
                            since=since,
                        )
                        rendered = store.render(
                            conversations,
                            run_id=run.id,
                            days=days,
                            since=since,
                            notes={**notes, "conversations": len(conversations), "days": days},
                            now=now,
                        )
                        documents = {named[name]: text for name, text in rendered.items()}
                        await self.db.save_effect_progress(
                            conn,
                            execution_key=key,
                            result={
                                "documents": documents,
                                "paths": named,
                                "count": len(conversations),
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
                        documents={path: text.encode() for path, text in documents.items()},
                        paths=named,
                        limits=store.LIMITS,
                        message=f"{self.key} {run.id} [{key}]",
                        intent=intent,
                        save_intent=save_intent,
                        validate_active=validate_active,
                    )
                publication = {
                    "canonical_commit_sha": revision,
                    "artifact_path": named["inbox.md"],
                    "count": saved.get("count", notes.get("conversations", 0)),
                }
                await self.db.complete_effect(conn, execution_key=key, result=publication)
        projection = f"{run.id}:inbox:projection"
        async with self.db.effect_lock(projection, self.key) as (conn, saved):
            if saved and saved.status == "completed":
                return
            await self.db.start_effect(conn, execution_key=projection, operation=self.key)
            sha, path = publication["canonical_commit_sha"], publication["artifact_path"]
            summary_notes = {
                **notes,
                "conversations": publication.get("count", notes.get("conversations", 0)),
                "days": days,
            }
            summary = " ".join(filter(None, (notes.get("notice"), store.sentence(summary_notes))))
            await self.db._complete_readonly_report_projection(
                conn,
                execution_key=projection,
                run_id=run.id,
                canonical_commit_sha=sha,
                artifact_path=path,
                artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{path}",
                summary=summary.strip(),
                workflow_key=self.key,
            )

    @activity.defn(name="linkedin_inbox_failure")
    async def inbox_failure(self, argument: str | dict) -> None:
        await self._failure(argument)
