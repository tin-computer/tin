"""Activities for `social.linkedin_messages`: send one message to each person a member named,
one at a time, from the account's saved session.

The workflow asks what to do next and follows: send, wait, or finish once nothing is left to
send. Every decision about time (the window, the gap, the caps, a pause) is made here from
Postgres, so the workflow's history holds only message IDs, waits and outcomes; names and the
message's words stay in Postgres and Files. Each send is receipted before the session reaches
LinkedIn, and a send that may have gone out is never repeated.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import linkedin_messages_store as store
from tin_lite import linkedin_requests as requests
from tin_lite.connection_collection import CollectionError, account_of
from tin_lite.failures import failure_projection, split_failure_input
from tin_lite.integrations import IntegrationAuthorizationError, IntegrationUpstreamError
from tin_lite.linkedin_engagers_activities import saved_session
from tin_lite.linkedin_messages import KNOWN_MAX, MessageResult
from tin_lite.organic_audit_publication import publish_artifacts
from tin_lite.workflow_inputs import WorkflowInputError

logger = logging.getLogger(__name__)

KEY = store.KEY
MESSAGE_OPERATION = "linkedin_message_v1"
LIMIT = 200_000
FALLBACK = "Tin couldn't finish sending your LinkedIn messages. The ones not sent didn't go."
# A campaign's message: its sandbox reads the thread with the person before it sends.
GUARDED_SECONDS = 270
SECONDS = 110
# A message whose thread couldn't be read tries again after this, and after a few tries waits
# for the next day's run.
UNCHECKED_WAIT = 1800
UNCHECKED_TRIES = 3
# What stops all sending from the account until its owner resumes it.
STOPPING = frozenset(
    {"challenge", "session_expired", "account_changed", "access_denied", "rate_limited"}
)


def _heartbeat(detail) -> None:
    if activity.in_activity():
        activity.heartbeat(detail)


async def _beating(awaitable):
    """Wait for a sandbox's answer, telling Temporal the activity is alive meanwhile."""

    task = asyncio.ensure_future(awaitable)
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=30)
            if done:
                return task.result()
            _heartbeat({"summary": "sending"})
    finally:
        if not task.done():
            task.cancel()


def report_path(run_id) -> str:
    return f"{store.FOLDER}/{run_id}.md"


class LinkedInMessagesActivities:
    def __init__(self, *, database, storage, settings, cipher, cloud):
        self.db, self.storage, self.settings = database, storage, settings
        self.cipher, self.cloud = cipher, cloud

    async def _active(self, run_id, *, conn=None):
        run = await self.db.get_run(UUID(str(run_id)), conn=conn)
        if not run or run.executor != KEY or run.status.value not in {"pending", "running"}:
            raise ApplicationError(
                "These LinkedIn messages are no longer active.", non_retryable=True
            )
        return run

    def _timezone(self, run) -> str | None:
        return (run.input or {}).get("timezone") or None

    async def _progress(self, run, summary: str, current: int = 1) -> None:
        await self.db.project_run_progress(
            run_id=run.id, mode="steps", step="send", current=current, total=2, summary=summary
        )
        _heartbeat({"summary": summary})

    @activity.defn(name="linkedin_messages_prepare")
    async def prepare(self, run_id: str) -> dict:
        """Check the inputs and the account, then line up everyone named. Safe to repeat."""

        run = await self._active(run_id)
        inputs = run.input or {}
        try:
            profiles = store.profiles_of(inputs.get("people"))
            message = store.checked_message(inputs.get("message"))
            store.checked_timezone(inputs.get("timezone"))
        except store.MessageInputError as error:
            raise WorkflowInputError(str(error)) from None
        member = account_of(run)
        # The account's saved session: a run that can't reach it stops here, before anything
        # is lined up.
        await saved_session(self.db, self.settings, self.cipher, run.project_id, member)
        async with self.db.pool.acquire() as conn:
            settings = await requests.sending(conn, run.project_id, member)
            if settings["set"] and not settings["on"]:
                raise WorkflowInputError(
                    "Sending is turned off on this LinkedIn card. Its owner can turn it on "
                    "under Integrations."
                )
            if not settings["set"]:
                # Sending is on for an account whose owner never set it, once it reads in the
                # cloud (the session check above), as for connection requests. Recording it
                # gives LinkedIn's first warning a setting to pause.
                await requests.set_sending(
                    conn,
                    run.project_id,
                    member,
                    enabled=True,
                    consent_version=requests.CONSENT_VERSION,
                )
            counts = await store.queue(conn, run.id, run.project_id, member, profiles, message)
        await self.db.mark_run_running(run.id)
        await self._progress(run, "Sending your LinkedIn messages, one at a time")
        return {"queued": counts.get("queued", 0), "repeat": counts.get("repeat", 0)}

    @activity.defn(name="linkedin_messages_next")
    async def next(self, run_id: str) -> dict:
        run = await self._active(run_id)
        async with self.db.pool.acquire() as conn:
            return await store.next_step(conn, run.id, datetime.now(UTC), self._timezone(run))

    async def _settle(self, row_id: UUID, outcome: str, **found) -> str:
        async with self.db.pool.acquire() as conn, conn.transaction():
            return await store.settle(conn, row_id, outcome, **found)

    async def _pause(self, member: str, code: str) -> None:
        async with self.db.pool.acquire() as conn:
            await requests.pause(conn, member, code)

    @activity.defn(name="linkedin_messages_send")
    async def send(self, control: dict) -> dict:
        run = await self._active(control["run_id"])
        return await self.send_row(run, UUID(control["message_id"]))

    async def send_row(self, run, row_id: UUID) -> dict:
        """Send one of the run's messages when its turn has come. A campaign's run
        (outreach.linkedin_campaign) sends its rows through here too: each carries its own words."""

        row = await self.db.pool.fetchrow("SELECT * FROM linkedin_messages WHERE id = $1", row_id)
        if row is None or row["run_id"] != run.id:
            return {"outcome": "skip", "skip": True}
        if row["status"] == "queued":
            async with self.db.pool.acquire() as conn, conn.transaction():
                reserved = await store.reserve(conn, row_id, datetime.now(UTC), self._timezone(run))
            if not reserved.get("go"):
                return {"outcome": "skip" if reserved.get("skip") else "wait", **reserved}
            row = await self.db.pool.fetchrow(
                "SELECT * FROM linkedin_messages WHERE id = $1", row_id
            )
        elif row["status"] != "sending":
            # Already settled: a retry of a send that finished.
            return {"outcome": "skip", "skip": True, "status": row["status"]}
        # Each turn has its own receipt: a turn that never reached LinkedIn can go again, and
        # one that may have reached it never does.
        key = f"{run.id}:messages:{row_id}:{row['tries']}"
        receipt = await self.db.get_effect(key)
        try:
            session, actor = await saved_session(
                self.db, self.settings, self.cipher, run.project_id, row["member"]
            )
        except IntegrationAuthorizationError:
            if receipt is None:
                async with self.db.pool.acquire() as conn:
                    await store.requeue(conn, row_id)
                await self._pause(row["member"], "session_expired")
            return {"outcome": "paused"}
        except (WorkflowInputError, IntegrationUpstreamError):
            if receipt is None:
                async with self.db.pool.acquire() as conn:
                    await store.requeue(conn, row_id)
            return {"outcome": "wait", "wait": 6 * 3600}
        answer, code = await self._message(run, key, row, session, actor)
        if code is None and answer.outcome == "unchecked":
            # The thread couldn't be read down to the run's start, and nothing went: the
            # message waits, as for a send that never reached LinkedIn.
            async with self.db.pool.acquire() as conn:
                await store.requeue(conn, row_id)
            tries = row["tries"] or 0
            return {
                "outcome": "wait",
                "wait": UNCHECKED_WAIT if tries < UNCHECKED_TRIES else 6 * 3600,
            }
        if code is None and answer.outcome == "moved":
            # Someone wrote in the thread since the run's inbox read: nothing went, and the
            # next run's read says whether it was a reply or the sender's own message.
            status = await self._settle(
                row_id, "not_sent", target=answer.member, first_name=answer.first_name
            )
            return {"outcome": "moved", "status": status}
        if code == "again":
            # Nothing reached LinkedIn: the message waits its turn again.
            async with self.db.pool.acquire() as conn:
                await store.requeue(conn, row_id)
            return {"outcome": "wait", "wait": 3600}
        if code in STOPPING:
            # The session couldn't be used: nothing went, and the account pauses.
            async with self.db.pool.acquire() as conn:
                await store.requeue(conn, row_id)
            await self._pause(row["member"], code)
            return {"outcome": "paused"}
        if code is not None:
            status = await self._settle(row_id, code)
            return {"outcome": code, "status": status}
        status = await self._settle(
            row_id,
            answer.outcome,
            target=answer.member,
            first_name=answer.first_name,
            thread=answer.thread,
            message_urn=answer.message,
        )
        # A refusal is this one person's (they take no messages, say): the rest still go.
        return {"outcome": answer.outcome, "status": status}

    async def _message(self, run, key: str, row, session, actor):
        """One receipted send: (answer, None), or (None, reason). An interrupted send whose
        sandbox started is uncertain; one that never reached a sandbox goes again ("again")."""

        async with self.db.effect_lock(key, MESSAGE_OPERATION) as (conn, receipt):
            if receipt is not None:
                saved = receipt.result or {}
                if receipt.status == "completed":
                    if saved.get("outcome") == "error":
                        return None, saved.get("reason") or "uncertain"
                    return MessageResult.model_validate(saved["answer"]), None
                if saved.get("sandbox_id"):
                    await self.cloud.cleanup(saved["sandbox_id"])
                    await self.db.complete_effect(
                        conn, execution_key=key, result={"outcome": "error", "reason": "uncertain"}
                    )
                    return None, "uncertain"
                await self.db.complete_effect(
                    conn, execution_key=key, result={"outcome": "error", "reason": "again"}
                )
                return None, "again"
            guard = await self._guard(run, row, conn) if row["enrollment_id"] else None
            await self.db.start_effect(conn, execution_key=key, operation=MESSAGE_OPERATION)
            try:
                packet = {
                    "kind": "linkedin_message",
                    "profile": row["profile"],
                    # A campaign's message carries the words written for this person.
                    "message": row["body"] or run.input["message"],
                    "origin_token": store.origin_token(row["id"]),
                    "actor": actor,
                }
                if guard is not None:
                    packet["guard"] = guard
                raw = await _beating(
                    self.cloud.engagement(
                        conn,
                        execution_key=key,
                        run_id=run.id,
                        session=session,
                        packet=packet,
                        seconds=SECONDS if guard is None else GUARDED_SECONDS,
                    )
                )
                answer = MessageResult.model_validate(raw)
                if answer.profile != row["profile"]:
                    raise ValueError("profile")
            except CollectionError as error:
                progress = (await self.db.get_effect(key, conn=conn)).result or {}
                if error.code in STOPPING:
                    reason = error.code
                elif not progress.get("sandbox_id"):
                    # No sandbox ever started: nothing reached LinkedIn.
                    reason = "again"
                else:
                    reason = "uncertain"
                await self.db.complete_effect(
                    conn, execution_key=key, result={"outcome": "error", "reason": reason}
                )
                return None, reason
            except ValueError:
                await self.db.complete_effect(
                    conn, execution_key=key, result={"outcome": "error", "reason": "uncertain"}
                )
                return None, "uncertain"
            current = (await self.db.get_effect(key, conn=conn)).result or {}
            await self.db.complete_effect(
                conn, execution_key=key, result={**current, "answer": answer.model_dump()}
            )
            return answer, None

    async def _guard(self, run, row, conn) -> dict:
        """What a campaign's message checks the thread against: when its run began (the run's
        inbox read came after), and Tin's own words to the person, which aren't news."""

        began = await conn.fetchval("SELECT created_at FROM workflow_runs WHERE id = $1", run.id)
        known = await conn.fetch(
            """SELECT body FROM linkedin_messages
               WHERE project_id = $1 AND member = $2 AND id <> $3 AND body IS NOT NULL
                 AND status IN ('sending', 'sent', 'uncertain')
                 AND (lower(profile) = lower($4) OR (target IS NOT NULL AND target = $5))
               ORDER BY COALESCE(sent_at, attempted_at) DESC NULLS LAST LIMIT $6""",
            row["project_id"],
            row["member"],
            row["id"],
            row["profile"],
            row["target"],
            KNOWN_MAX,
        )
        return {
            "since_ms": int(began.timestamp() * 1000),
            "known": [item["body"] for item in known],
        }

    @activity.defn(name="linkedin_messages_finish")
    async def finish(self, run_id: str) -> None:
        run = await self._active(run_id)
        rows = await self.db.pool.fetch(
            "SELECT * FROM linkedin_messages WHERE run_id = $1 ORDER BY position", run.id
        )
        counts: dict[str, int] = {}
        for row in rows:
            counts[row["status"]] = counts.get(row["status"], 0) + 1
        summary = store.summary_sentence(counts)
        async with self.db.pool.acquire() as conn:
            timezone = self._timezone(run) or await requests.founder_timezone(conn, run.project_id)
        project = await self.db.get_project(run.project_id)
        path = report_path(run.id)
        key = f"{run.id}:messages:report"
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

                    document = store.report(rows, run.input["message"], summary, timezone)
                    revision = await publish_artifacts(
                        storage=self.storage,
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        documents={path: document.encode()},
                        paths={f"{run.id}.md": path},
                        limits={f"{run.id}.md": LIMIT},
                        message=f"{KEY} {run.id} [{key}]",
                        intent=(receipt.result or {}).get("publication") if receipt else None,
                        save_intent=save_intent,
                        validate_active=validate_active,
                        replaceable=frozenset({path}),
                    )
                publication = {"canonical_commit_sha": revision, "artifact_path": path}
                await self.db.complete_effect(conn, execution_key=key, result=publication)
        projection = f"{run.id}:messages:projection"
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
                artifact_path=path,
                artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{path}",
                summary=summary,
                workflow_key=KEY,
            )

    @activity.defn(name="linkedin_messages_failure")
    async def failure(self, argument: str | dict) -> None:
        run_id, passed = split_failure_input(argument)
        run = await self.db.get_run(UUID(str(run_id)))
        if not run or run.executor != KEY:
            return
        # Nothing still waiting goes once the run has failed.
        async with self.db.pool.acquire() as conn:
            await store.lapse(conn, run.id)
        await self.db.project_failure(run_id=run.id, **failure_projection(passed, FALLBACK))
