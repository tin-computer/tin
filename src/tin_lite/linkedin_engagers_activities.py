"""Activities for `social.linkedin_engagers` (#435).

Reads run in the LinkedIn sandbox with the founder's saved session, each under an effect
receipt: the receipt holds a read's answer only until its people are written, then keeps
counts. An interrupted read is never silently bought again. Temporal sees post URNs, page
offsets and counts.
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from uuid import UUID

from temporalio import activity
from temporalio.exceptions import ApplicationError

from tin_lite import linkedin_engagers as engagers
from tin_lite import linkedin_requests as requests
from tin_lite import people_icp, people_rating
from tin_lite import people_records as records
from tin_lite.connection_collection import (
    PROVIDER,
    CollectionError,
    account_of,
    cloud_ready,
)
from tin_lite.connection_collection_connection import permission, usable
from tin_lite.connection_collection_store import document
from tin_lite.failures import failure_projection, split_failure_input
from tin_lite.integrations import (
    IntegrationAuthorizationError,
    IntegrationError,
    IntegrationRateLimitedError,
    IntegrationUpstreamError,
)
from tin_lite.linkedin_cloud import ENGAGEMENT_OPERATION
from tin_lite.linkedin_engagement import PostsResult, ReactionsResult
from tin_lite.linkedin_feed import CommentersResult
from tin_lite.linkedin_invitations import RelationshipsResult
from tin_lite.official_profiles import project_official_profiles
from tin_lite.organic_audit_publication import publish_artifacts
from tin_lite.workflow_inputs import WorkflowInputError

logger = logging.getLogger(__name__)

KEY = engagers.KEY
FALLBACK = "Tin couldn't finish reading who engaged with your LinkedIn posts. Try again later."
# Reasons that end every read in the run: the account needs its owner, or LinkedIn objected.
STOPS = frozenset(
    {"session_expired", "account_changed", "challenge", "rate_limited", "access_denied"}
)
SAYS = {
    "session_expired": (
        "Your saved LinkedIn session has expired. Open Chrome, where Tin for Chrome is signed "
        "in to LinkedIn, and Tin refreshes it; then run this again."
    ),
    "account_changed": (
        "The LinkedIn account signed in to Chrome isn't the one connected to this project. "
        "Sign in to LinkedIn as yourself in Chrome, or reconnect LinkedIn under Integrations, "
        "then run this again."
    ),
    "challenge": (
        "LinkedIn asked to verify your account, so Tin stopped reading. Open LinkedIn in "
        "Chrome and finish its check, then run this again."
    ),
    "rate_limited": "LinkedIn asked Tin to slow down, so Tin stopped reading for now.",
    "access_denied": "LinkedIn refused to show this, so Tin stopped reading for now.",
    "read_interrupted": "An earlier read was interrupted, so Tin skipped it rather than repeat it.",
}


def _heartbeat(detail) -> None:
    if activity.in_activity():
        activity.heartbeat(detail)


# A paced read of 20 people takes about three minutes; it heartbeats this often meanwhile, well
# inside the workflows' two-minute heartbeat timeout.
BEAT_SECONDS = 30


@asynccontextmanager
async def beating(kind: str):
    """Heartbeat while a sandbox read runs, so one longer than the heartbeat timeout isn't
    cancelled and then refused as interrupted."""

    async def beat():
        while True:
            await asyncio.sleep(BEAT_SECONDS)
            _heartbeat({"waiting": kind})

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()


def refusal(code: str) -> Exception:
    """The founder-facing failure for a read that stopped the whole run."""

    text = SAYS.get(code)
    if code in {"session_expired", "account_changed", "challenge"}:
        return IntegrationAuthorizationError(text)
    if code == "rate_limited":
        return IntegrationRateLimitedError(text)
    if code in {"access_denied", "read_interrupted"}:
        return IntegrationError(text)
    if code in {"unsupported_contract", "unsupported_identity", "unsupported_search_contract"}:
        return IntegrationError("LinkedIn answered in a form Tin doesn't read yet.")
    return IntegrationUpstreamError("Tin's LinkedIn reader didn't finish. Try again later.")


async def saved_session(db, settings, cipher, project_id, member) -> tuple[dict, dict]:
    """A member's saved session and LinkedIn account, under the collection's own checks: cloud
    reading allowed, a live session from a paired browser, and the member's own connection."""

    if not cloud_ready(settings) or cipher is None:
        raise IntegrationUpstreamError("Tin's LinkedIn reader isn't available right now.")
    # Each member has their own LinkedIn connection; a run reads its starter's posts.
    connection = await db.pool.fetchrow(
        """SELECT * FROM integration_connections
           WHERE project_id = $1 AND provider_key = $2 AND status = 'connected'
             AND connected_by_clerk_user_id = $3""",
        project_id,
        PROVIDER,
        member,
    )
    if connection is None:
        raise IntegrationAuthorizationError(
            "Connect your own LinkedIn under Integrations, with Tin for Chrome, first."
        )
    config = document(connection["configuration"])
    if not permission(config) or not usable(config) or not connection["credential_ciphertext"]:
        raise IntegrationAuthorizationError(
            "Turn on cloud reading on the LinkedIn card, then open Chrome so Tin for "
            "Chrome can save your session."
        )
    if not await db.pool.fetchval(
        """SELECT EXISTS (SELECT 1 FROM connection_extension_devices
           WHERE connection_id = $1 AND revoked_at IS NULL)""",
        connection["id"],
    ):
        raise IntegrationAuthorizationError(SAYS["session_expired"])
    sealed = json.loads(
        cipher.decrypt(
            connection["credential_ciphertext"],
            context=f"credential:{project_id}:{PROVIDER}",
        )
    )
    if sealed.get("version") != 2 or not isinstance(sealed.get("actor"), dict):
        raise IntegrationAuthorizationError(SAYS["session_expired"])
    if datetime.fromisoformat(sealed["expires_at"]) <= datetime.now(UTC):
        raise IntegrationAuthorizationError(SAYS["session_expired"])
    return sealed["session"], sealed["actor"]


async def _relationships(db, cloud, run, member, key, targets, session, actor):
    """One receipted read of where the member stands with `targets`: (states, None), or
    (None, why). `interrupted` when the read started and its answer never got saved."""

    async with db.effect_lock(key, ENGAGEMENT_OPERATION) as (conn, receipt):
        if receipt is not None:
            saved = receipt.result or {}
            if receipt.status == "completed":
                return saved.get("states"), saved.get("reason")
            if saved.get("sandbox_id"):
                await cloud.cleanup(saved["sandbox_id"])
            await db.complete_effect(
                conn, execution_key=key, result={"outcome": "error", "reason": "interrupted"}
            )
            return None, "interrupted"
        await db.start_effect(conn, execution_key=key, operation=ENGAGEMENT_OPERATION)
        try:
            async with beating("linkedin_relationships"):
                raw = await cloud.engagement(
                    conn,
                    execution_key=key,
                    run_id=run.id,
                    session=session,
                    packet={"kind": "linkedin_relationships", "members": targets, "actor": actor},
                )
            result = RelationshipsResult.model_validate(raw)
        except (CollectionError, ValueError) as error:
            code = getattr(error, "code", "unsupported_contract")
            await db.complete_effect(
                conn, execution_key=key, result={"outcome": "error", "reason": code}
            )
            if code in STOPS:
                async with db.pool.acquire() as other:
                    await requests.pause(other, member, code)
            return None, code
        states = {p.member: p.state for p in result.people}
        await db.complete_effect(conn, execution_key=key, result={"states": states})
        return states, None


async def read_accepted(db, settings, cipher, cloud, run, *, key: str) -> dict:
    """Read who accepted the connection requests of the run's member (account_of) on its
    project that still wait for an answer: one receipted read of up to 20, least recently read
    first. A read that can't run counts as done for today; LinkedIn objecting pauses their
    sending, as a send would. It only reads, so one lost on the way (a restart, a database
    connection that dropped while it waited) is read again, once, under its own receipt."""

    member = account_of(run)
    now = datetime.now(UTC)
    async with db.pool.acquire() as conn:
        waiting = await requests.checking(conn, run.project_id, member, now)
        if not waiting:
            await requests.read_at(conn, run.project_id, member, now)
            return {"outcome": "nothing"}
    try:
        session, actor = await saved_session(db, settings, cipher, run.project_id, member)
    except (IntegrationAuthorizationError, WorkflowInputError, IntegrationUpstreamError):
        async with db.pool.acquire() as conn:
            await requests.read_at(conn, run.project_id, member, now)
            await requests.read_went(conn, run.project_id, member, "daily", "session")
        return {"outcome": "unread"}
    states, failed = None, None
    for attempt in (key, f"{key}:again"):
        states, failed = await _relationships(
            db, cloud, run, member, attempt, [row["target"] for row in waiting], session, actor
        )
        if failed != "interrupted":
            break
    async with db.pool.acquire() as conn, conn.transaction():
        if states is None:
            await requests.read_at(conn, run.project_id, member, now)
            await requests.read_went(conn, run.project_id, member, "daily", str(failed or "unread"))
            return {"outcome": "unread"}
        counts = await requests.checked(conn, run.project_id, member, states, now, run_id=run.id)
        await requests.read_went(conn, run.project_id, member, "daily")
    return {"outcome": "read", **counts}


class LinkedInEngagersActivities:
    # The workflow these activities serve, the prefix of their receipts, the scoring step's
    # place in the run's progress and the founder's line when a run fails; the profile viewers
    # workflow reuses the ICP read and the scoring with its own.
    key = KEY
    prefix = "engagers"
    score_step = (2, 4)
    fallback = FALLBACK

    def __init__(
        self,
        *,
        database,
        storage,
        settings,
        cipher,
        cloud,
        router,
        integrations=None,
        temporal=None,
    ):
        self.db, self.storage, self.settings = database, storage, settings
        self.cipher, self.cloud, self.router = cipher, cloud, router
        # Connection requests to the people a read finds start the member's sending run.
        self.integrations, self.temporal = integrations, temporal

    async def _active(self, run_id, *, conn=None):
        run = await self.db.get_run(UUID(str(run_id)), conn=conn)
        if not run or run.executor != self.key or run.status.value not in {"pending", "running"}:
            raise ApplicationError("This LinkedIn read is no longer active.", non_retryable=True)
        return run

    async def _progress(self, run_id, step: str, current: int, total: int, summary: str):
        await self.db.project_run_progress(
            run_id=run_id, mode="steps", step=step, current=current, total=total, summary=summary
        )
        _heartbeat({"step": step})

    async def _alert(self, run) -> None:
        """Post the strong and good fits this read found in the project's channel, when the
        reader is its alert sender (rb2b_alerts). A read asks nobody to connect: connection
        requests to the people who engaged go through a campaign. A post that can't go never
        stops the read."""

        try:
            from tin_lite import rb2b_alerts

            if self.integrations is not None:
                await rb2b_alerts.linkedin(self.db, self.settings, self.integrations.slack, run)
        except Exception:  # noqa: BLE001 - the read's own work is done
            logger.exception("A LinkedIn read's alerts could not be posted.")

    async def _session(self, run) -> tuple[dict, dict]:
        # The starter's own session, or the member's its `account` input names.
        member = account_of(run)
        if member != run.started_by_clerk_user_id and not await self.db.has_project_access(
            project_id=run.project_id, clerk_user_id=member
        ):
            raise IntegrationAuthorizationError(
                "The member whose LinkedIn this run reads is no longer on the project."
            )
        return await saved_session(self.db, self.settings, self.cipher, run.project_id, member)

    async def _prepare_icp(self, run) -> None:
        """The ICP file at the project's head, kept in a receipt so every step scores against
        the same words."""

        project = await self.db.get_project(run.project_id)
        key = f"{run.id}:{self.prefix}:icp"
        async with self.db.effect_lock(key, self.key) as (conn, receipt):
            if not (receipt and receipt.status == "completed"):
                await self.db.start_effect(conn, execution_key=key, operation=self.key)
                await self.db.complete_effect(
                    conn, execution_key=key, result=await people_icp.read_icp(self.storage, project)
                )
            await records.ensure_fields(conn, run.project_id)

    @activity.defn(name="linkedin_engagers_prepare")
    async def prepare(self, run_id: str) -> None:
        run = await self._active(run_id)
        await self._session(run)
        await self._prepare_icp(run)
        await self.db.mark_run_running(run.id)
        await self._progress(run.id, "posts", 0, 4, "Reading your LinkedIn posts")

    async def _read(self, run, key: str, packet: dict, model):
        """One receipted sandbox read: (answer, None), or (None, reason) when it can't run."""

        session, actor = await self._session(run)
        async with self.db.effect_lock(key, ENGAGEMENT_OPERATION) as (conn, receipt):
            if receipt is not None:
                saved = receipt.result or {}
                if receipt.status == "completed":
                    if saved.get("outcome") == "error":
                        return None, saved.get("reason") or "cloud_failed"
                    return saved, "done"
                if "response" not in saved:
                    # Started, never answered: clean up, and don't buy the same read again.
                    if saved.get("sandbox_id"):
                        await self.cloud.cleanup(saved["sandbox_id"])
                    return None, "read_interrupted"
                return model.model_validate(saved["response"]), None
            await self.db.start_effect(conn, execution_key=key, operation=ENGAGEMENT_OPERATION)
            try:
                answer = await self.cloud.engagement(
                    conn,
                    execution_key=key,
                    run_id=run.id,
                    session=session,
                    packet={**packet, "actor": actor},
                )
                parsed = model.model_validate(answer)
            except CollectionError as error:
                await self.db.complete_effect(
                    conn, execution_key=key, result={"outcome": "error", "reason": error.code}
                )
                return None, error.code
            except ValueError:
                await self.db.complete_effect(
                    conn,
                    execution_key=key,
                    result={"outcome": "error", "reason": "unsupported_contract"},
                )
                return None, "unsupported_contract"
            # Kept until the people are written, so a retry never reads LinkedIn twice.
            current = (await self.db.get_effect(key, conn=conn)).result or {}
            await self.db.save_effect_progress(
                conn, execution_key=key, result={**current, "response": parsed.model_dump()}
            )
            return parsed, None

    @activity.defn(name="linkedin_engagers_posts")
    async def posts(self, run_id: str) -> list[dict]:
        run = await self._active(run_id)
        key = f"{run.id}:engagers:posts"
        parsed, reason = await self._read(
            run,
            key,
            {
                "kind": "linkedin_posts",
                "window_days": engagers.window_of(run),
                "limit": engagers.MAX_POSTS,
            },
            PostsResult,
        )
        if reason == "done":
            return parsed["posts"]
        if reason:
            raise refusal(reason)
        posts = [
            {
                "activity_urn": post.activity_urn,
                "thread_urn": post.thread_urn,
                "published_at": post.published_at,
                "comments": post.comments,
            }
            for post in parsed.posts
        ]
        async with self.db.effect_lock(key, ENGAGEMENT_OPERATION) as (conn, _receipt):
            await self.db.complete_effect(
                conn, execution_key=key, result={"posts": posts, "complete": parsed.complete}
            )
        count = len(posts)
        await self._progress(
            run.id,
            "reactions",
            1,
            4,
            f"Reading who engaged with {count} post{'s' if count != 1 else ''}"
            if count
            else f"No posts from the last {engagers.window_of(run)} days",
        )
        return posts

    @activity.defn(name="linkedin_engagers_reactions")
    async def reactions(self, control: dict) -> dict:
        return await self._people(control, "reactions", ReactionsResult, engagers.record_reactions)

    @activity.defn(name="linkedin_engagers_comments")
    async def comments(self, control: dict) -> dict:
        return await self._people(control, "comments", CommentersResult, engagers.record_comments)

    @activity.defn(name="linkedin_engagers_company_posts")
    async def company_posts(self, run_id: str) -> dict:
        """The company page's own posts, when the run or the project names a page. A page that
        can't be read never stops the member's own posts from being read."""

        run = await self._active(run_id)
        setting = await project_official_profiles(self.db.pool, project_id=run.project_id)
        page = engagers.company_page(run, setting["profiles"])
        if page is None:
            return {"outcome": "nothing", "reason": None, "posts": []}
        key = f"{run.id}:engagers:company_posts"
        parsed, reason = await self._read(
            run,
            key,
            {
                "kind": "linkedin_company_posts",
                "company": page,
                "window_days": engagers.window_of(run),
                "limit": engagers.MAX_POSTS,
            },
            PostsResult,
        )
        if reason == "done":
            return {"outcome": "read", "reason": None, "posts": parsed["posts"]}
        if reason:
            outcome = "stopped" if reason in STOPS else "unread"
            return {"outcome": outcome, "reason": reason, "posts": []}
        posts = [
            {
                "activity_urn": post.activity_urn,
                "thread_urn": post.thread_urn,
                "published_at": post.published_at,
                "comments": post.comments,
                "company_page": True,
            }
            for post in parsed.posts
        ]
        async with self.db.effect_lock(key, ENGAGEMENT_OPERATION) as (conn, _receipt):
            await self.db.complete_effect(
                conn, execution_key=key, result={"posts": posts, "complete": parsed.complete}
            )
        return {"outcome": "read", "reason": None, "posts": posts}

    async def _people(self, control: dict, what: str, model, record) -> dict:
        """One read of who reacted to a post or commented on it (`what`), written as people."""

        run = await self._active(control["run_id"])
        post = {name: control[name] for name in ("activity_urn", "thread_urn", "published_at")}
        start = int(control["start"])
        key = f"{run.id}:engagers:{what}:{post['thread_urn']}:{start}"
        parsed, reason = await self._read(
            run,
            key,
            {
                "kind": f"linkedin_{what}",
                "activity_urn": post["activity_urn"],
                "thread_urn": post["thread_urn"],
                "start": start,
            },
            model,
        )
        if reason == "done":
            return parsed
        if reason:
            outcome = "stopped" if reason in STOPS else "unread"
            return {
                "outcome": outcome,
                "reason": reason,
                "people": 0,
                "next_start": None,
                "capped": False,
            }
        async with self.db.effect_lock(key, ENGAGEMENT_OPERATION) as (conn, _receipt):
            async with conn.transaction():
                counts = await record(
                    conn,
                    project_id=run.project_id,
                    run_id=run.id,
                    member=account_of(run),
                    post={**post, "company_page": control.get("company_page") is True},
                    people=[person.model_dump() for person in parsed.people],
                )
                result = {
                    "outcome": "read",
                    "reason": None,
                    "people": counts["people"],
                    "next_start": parsed.next_start,
                    "capped": parsed.capped,
                }
                # The answer leaves the receipt with this; only counts stay.
                await self.db.complete_effect(conn, execution_key=key, result=result)
        _heartbeat({"thread": post["thread_urn"], "start": start})
        return result

    async def _route_pinned(self, run) -> None:
        definition = json.loads(
            await self.storage.read_canonical_artifact(
                repo_id="registry/workflows",
                commit_sha=run.definition_commit_sha,
                path=f"workflows/{self.key}.json",
            )
        )
        served = [
            {
                "key": route.key,
                "provider": route.provider.value,
                "model": route.model,
                "capabilities": sorted(c.value for c in route.capabilities),
            }
            for route in (people_icp.ROUTE, engagers.LEGACY_ROUTE)
        ]
        if definition.get("model_route") not in served:
            raise ApplicationError("Worker does not serve this scoring model.", non_retryable=True)

    @activity.defn(name="linkedin_engagers_score")
    async def score(self, run_id: str) -> None:
        await self._score(run_id)

    async def _score(self, run_id: str) -> None:
        run = await self._active(run_id)
        icp = (await self.db.get_effect(f"{run.id}:{self.prefix}:icp")).result or {}
        if not icp.get("profiles"):
            return
        if not people_rating.available(self.router):
            # Without the rating model people stay unrated; the next run with it rates them.
            logger.warning("ICP rating skipped for run %s: its model isn't configured", run.id)
            return
        # The `rating` input: this run's newcomers by default, nobody, or the backlog too.
        rating = people_rating.rating_of(run)
        if rating == "none":
            return
        among = None
        if rating == "newcomers":
            async with self.db.pool.acquire() as conn:
                among = await people_rating.read_by(conn, run.id)
            if not among:
                return
        await self._route_pinned(run)
        project = await self.db.get_project(run.project_id)
        await self._progress(run.id, "score", *self.score_step, "Rating people against your ICP")
        await people_rating.rate_unrated(
            self.db,
            self.router,
            run,
            text=await people_rating.icp_text(self.storage, project, icp),
            profiles=icp["profiles"],
            definition=people_rating.definition_for(icp),
            operation=self.key,
            step=f"linkedin_{self.prefix}",
            among=among,
            heartbeat=_heartbeat,
        )

    @activity.defn(name="linkedin_engagers_publish")
    async def publish(self, control: dict) -> None:
        run = await self._active(control["run_id"])
        notes = dict(control["notes"])
        icp = (await self.db.get_effect(f"{run.id}:engagers:icp")).result or {}
        notes["icp"] = icp.get("path")
        notes["days"] = engagers.window_of(run)
        if notes.get("stopped"):
            notes["notice"] = SAYS.get(notes["stopped"], SAYS["access_denied"])
        notes["new_people"] = await self.db.pool.fetchval(
            "SELECT count(*) FROM records WHERE project_id = $1 AND source_run_id = $2",
            run.project_id,
            run.id,
        )
        if engagers.own(run):
            await self._alert(run)
        await self._progress(run.id, "publish", 3, 4, "Writing the list")
        project = await self.db.get_project(run.project_id)
        key = f"{run.id}:engagers:files"
        async with self.db.effect_lock(key, KEY) as (conn, receipt):
            if receipt and receipt.status == "completed":
                publication = receipt.result
            else:
                async with self.db.project_state_lock(conn, project.id):
                    saved = (receipt.result or {}) if receipt else {}
                    documents = saved.get("documents")
                    intent = saved.get("publication")
                    if not isinstance(documents, dict):
                        if receipt is None:
                            await self.db.start_effect(conn, execution_key=key, operation=KEY)
                        documents = engagers.render(
                            await engagers.engagers(conn, run.project_id, account_of(run)),
                            notes=notes,
                            now=datetime.now(UTC),
                        )
                        await self.db.save_effect_progress(
                            conn, execution_key=key, result={"documents": documents}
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
                        paths=engagers.PATHS,
                        limits=engagers.LIMITS,
                        message=f"{KEY} {run.id} [{key}]",
                        intent=intent,
                        save_intent=save_intent,
                        validate_active=validate_active,
                        # Tin's own list: each run replaces the last one.
                        replaceable=frozenset(engagers.PATHS.values()),
                    )
                publication = {
                    "canonical_commit_sha": revision,
                    "artifact_path": engagers.SUMMARY_PATH,
                }
                await self.db.complete_effect(conn, execution_key=key, result=publication)
        projection = f"{run.id}:engagers:projection"
        async with self.db.effect_lock(projection, KEY) as (conn, saved):
            if saved and saved.status == "completed":
                return
            await self.db.start_effect(conn, execution_key=projection, operation=KEY)
            sha, path = publication["canonical_commit_sha"], publication["artifact_path"]
            # What the founder can do comes first: the run's summary line is short.
            summary = " ".join(filter(None, (notes.get("notice"), engagers.sentence(notes))))
            await self.db._complete_readonly_report_projection(
                conn,
                execution_key=projection,
                run_id=run.id,
                canonical_commit_sha=sha,
                artifact_path=path,
                artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{path}",
                summary=summary.strip(),
                workflow_key=KEY,
            )

    async def _accepted(self, run_id: str) -> dict:
        """Who accepted the member's connection requests on the project, read about once a day
        by whichever of their LinkedIn reads comes first. History keeps only the count."""

        run = await self._active(run_id)
        async with self.db.pool.acquire() as conn:
            due = await requests.reading_due(
                conn, run.project_id, account_of(run), datetime.now(UTC)
            )
        if not due:
            return {"outcome": "nothing", "accepted": 0}
        read = await read_accepted(
            self.db,
            self.settings,
            self.cipher,
            self.cloud,
            run,
            key=f"{run.id}:{self.prefix}:accepted",
        )
        return {"outcome": read["outcome"], "accepted": read.get("accepted", 0)}

    @activity.defn(name="linkedin_engagers_accepted")
    async def accepted(self, run_id: str) -> dict:
        # A run on a teammate's account leaves reading acceptances to the member's own runs.
        if not engagers.own(await self._active(run_id)):
            return {"outcome": "nothing", "accepted": 0}
        return await self._accepted(run_id)

    @activity.defn(name="linkedin_engagers_failure")
    async def failure(self, argument: str | dict) -> None:
        await self._failure(argument)

    async def _failure(self, argument: str | dict) -> None:
        run_id, passed = split_failure_input(argument)
        run = await self.db.get_run(UUID(str(run_id)))
        if not run or run.executor != self.key:
            return
        await self.db.project_failure(run_id=run.id, **failure_projection(passed, self.fallback))
