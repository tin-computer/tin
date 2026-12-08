"""LinkedIn posting slots: the project's queue of approved posts, and the times Tin posts them.

A member queues posts from a batch, in order (`linkedin_queue`). Queueing is the approval: it
records the same approval a publish does, for each post's exact text, images, first comment
and account, with no preview to confirm first. The project's saved "LinkedIn posting slots"
workflow carries the times (every weekday at 9:00 to start with). When a slot comes, the
scheduled dispatcher hands it to `dispatch_slot`, which starts the ordinary publish run for the
post at the head of the queue, as the member who queued it. An empty queue passes the slot
without a run.

The queue posts what was queued. Saving a queued post in the reader queues the saved version
in its place; a change made any other way, such as an agent's commit, doesn't reach the queue.
A published post leaves the queue however it was published. A slot whose post fails to
publish keeps it at the head for the next slot. See docs/linkedin-posting.md.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from tin_lite.integrations import IntegrationError
from tin_lite.workflow_diagrams import DiagramEdge, DiagramNode, WorkflowDiagram

logger = logging.getLogger(__name__)

KEY = "social.linkedin_post_slots"
WORKFLOW_ID = UUID("5e0d3c1a-7f42-4b8e-9a61-2c4f8b3d9e07")
INPUT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {"project_id": {"type": "string", "format": "uuid"}},
    "required": ["project_id"],
}
DEFAULT_SCHEDULE = {
    "cadence": "weekly",
    "weekdays": ["monday", "tuesday", "wednesday", "thursday", "friday"],
    "local_time": "09:00",
}
PRESENTATION = WorkflowDiagram(
    direction="TD",
    nodes=(
        DiagramNode("slot", "wait", "A posting slot comes", "the days and time you saved"),
        DiagramNode("queue", "gate", "The next post in the queue", "queued from its batch"),
        DiagramNode("publish", "surface", "Post it on LinkedIn", "with its first comment"),
        DiagramNode("pass", "ghost", "The queue is empty", "the slot passes, nothing runs"),
    ),
    edges=(
        DiagramEdge("slot", "queue"),
        DiagramEdge("queue", "publish", "signal", "when a post is queued"),
        DiagramEdge("slot", "pass", "signal", "if the queue is empty"),
    ),
)
# A runaway guard: far more posts than any project queues at once.
MAX_QUEUE = 100

QUEUE = """
SELECT position, approval_id, draft_path, post_id, fingerprint, queued_by_clerk_user_id, queued_at
FROM linkedin_queue WHERE project_id = $1 ORDER BY position
"""
HEAD = QUEUE + " LIMIT 1"
APPEND = """
INSERT INTO linkedin_queue (
  project_id, position, approval_id, draft_path, post_id, fingerprint, queued_by_clerk_user_id
) VALUES ($1, $2, $3, $4, $5, $6, $7)
ON CONFLICT (project_id, draft_path, post_id) DO NOTHING
"""
REQUEUE = """
UPDATE linkedin_queue SET approval_id = $4, fingerprint = $5, queued_by_clerk_user_id = $6
WHERE project_id = $1 AND draft_path = $2 AND post_id = $3
"""
REMOVE_POST = (
    "DELETE FROM linkedin_queue WHERE project_id = $1 AND draft_path = $2 AND post_id = $3"
)
SLOTS = """
SELECT id, name, schedule, next_run_at, status FROM project_workflows
WHERE project_id = $1 AND workflow_id = $2 AND status <> 'archived'
ORDER BY created_at, id
LIMIT 1
"""
EVENT = """
INSERT INTO activity_events (project_id, event_type, details, summary, audience, dedupe_key)
VALUES ($1, $2, $3::jsonb, $4, 'product', $5)
ON CONFLICT (dedupe_key) WHERE dedupe_key IS NOT NULL DO NOTHING
"""
# What a post publishes, and whether it can: a change to any of them queues it again.
FIELDS = ("text", "target", "attachments", "first_comment", "readiness", "missing_assets")


def _title(text: str) -> str:
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    return line if len(line) <= 120 else f"{line[:119].rstrip()}…"


async def queued(db, project_id: UUID):
    return await db.pool.fetch(QUEUE, project_id)


async def clear_posted(db, project_id: UUID, path: str, post_id: str) -> None:
    """A post that went out leaves the queue, whether a slot or a member published it."""

    await db.pool.execute(REMOVE_POST, project_id, path, post_id)


async def _approval(db, approval_id) -> dict | None:
    receipt = await db.get_effect(f"linkedin:approved:{approval_id}")
    return receipt.result if receipt and receipt.status == "completed" else None


async def _approve(posts, project_id: UUID, actor: str, snapshot: dict) -> UUID:
    """Record the member's approval of the exact post, as a publish does."""

    from tin_lite.linkedin_posts import save_effect

    approval_id = await posts._approval_id(project_id, snapshot["fingerprint"])
    await save_effect(
        posts.db,
        f"linkedin:approved:{approval_id}",
        {**snapshot, "actor": actor, "approved_at": datetime.now(UTC).isoformat()},
    )
    return approval_id


async def requeue_changed(posts, project_id: UUID, actor: str, path, before, after) -> None:
    """A queued post saved with changes is queued again as saved, in the same place, approved
    by the member who saved it. One that can't be posted as saved leaves the queue."""

    db = posts.db
    for row in await queued(db, project_id):
        if row["draft_path"] != path:
            continue
        post_id = row["post_id"]
        old = next((post for post in before.get("posts", []) if post["id"] == post_id), None)
        new = next((post for post in after.get("posts", []) if post["id"] == post_id), None)
        if old is not None and new is not None and all(old.get(f) == new.get(f) for f in FIELDS):
            continue
        try:
            snapshot = await posts.snapshot(project_id, actor, path, post_id)
        except (IntegrationError, LookupError, ValueError) as exc:
            await db.pool.execute(REMOVE_POST, project_id, path, post_id)
            reason = str(exc) if isinstance(exc, ValueError) else "It can't be posted as saved."
            await _event(
                db,
                project_id,
                "linkedin_queue_left",
                {"draft_path": path, "post_id": post_id},
                f"A queued LinkedIn post changed and left the queue. {reason}",
                f"linkedin-queue:{row['approval_id']}:changed",
            )
            continue
        approval_id = await _approve(posts, project_id, actor, snapshot)
        await db.pool.execute(
            REQUEUE, project_id, path, post_id, approval_id, snapshot["fingerprint"], actor
        )


async def _event(db, project_id, kind, details, summary, dedupe_key) -> None:
    await db.pool.execute(EVENT, project_id, kind, json.dumps(details), summary, dedupe_key)


async def queue_titles(db, project_id: UUID) -> list[str]:
    """The first line of each queued post, in the order the slots post them."""

    titles = []
    for row in await queued(db, project_id):
        approval = await _approval(db, row["approval_id"]) or {}
        titles.append(_title(approval.get("text", "")) or "a queued post")
    return titles


async def slots(db, project_id: UUID):
    """The project's posting slots: the saved workflow that carries their times."""

    return await db.pool.fetchrow(SLOTS, project_id, WORKFLOW_ID)


def _schedule(row) -> dict:
    schedule = row["schedule"]
    return json.loads(schedule) if isinstance(schedule, str) else schedule or {}


def _slots_view(row) -> dict | None:
    if row is None:
        return None
    return {
        "project_workflow_id": str(row["id"]),
        "name": row["name"],
        "status": row["status"],
        "schedule": _schedule(row),
        "next_at": row["next_run_at"].isoformat() if row["next_run_at"] else None,
    }


def _slot_times(row, count: int) -> list[datetime | None]:
    """When each of the next `count` slots comes, while the slots are on."""

    from tin_lite.schedules import WorkflowSchedule, next_run_after

    times: list[datetime | None] = [None] * count
    if row is None or row["status"] != "active" or row["next_run_at"] is None or not count:
        return times
    schedule = WorkflowSchedule.model_validate(_schedule(row))
    at = row["next_run_at"]
    for index in range(count):
        times[index] = at
        at = next_run_after(schedule, at) if at else None
        if at is None:
            break
    return times


class Queue:
    """Queueing approved posts, taking them out, and what the reader shows of the queue."""

    def __init__(self, posts) -> None:
        self.posts = posts
        self.db = posts.db

    async def state(self, project_id: UUID, actor: str) -> dict[str, Any]:
        project = await self.posts.project(project_id, actor)
        configured = await slots(self.db, project_id)
        rows = await queued(self.db, project_id)
        times = _slot_times(configured, len(rows))
        items = []
        for row, at in zip(rows, times, strict=True):
            approval = await _approval(self.db, row["approval_id"]) or {}
            account = approval.get("account") or {}
            items.append(
                {
                    "path": row["draft_path"],
                    "post_id": row["post_id"],
                    "title": _title(approval.get("text", "")),
                    "account": {key: account.get(key) for key in ("urn", "kind", "name")},
                    "queued_at": row["queued_at"].isoformat(),
                    "queued_by_you": row["queued_by_clerk_user_id"] == actor,
                    "at": at.isoformat() if at else None,
                }
            )
        return {
            "queue": items,
            "slots": _slots_view(configured),
            # Where "Queue posts" opens: the newest batch, when the project has slots.
            "batch": await self._newest(project) if configured is not None else None,
        }

    async def _newest(self, project) -> str | None:
        paths, _ = await self.posts.storage.list_canonical_files(
            repo_id=project.state_repo_id, branch=project.canonical_branch
        )
        batches = [
            path
            for path in paths
            if path.startswith("social/linkedin/drafts/") and path.endswith(".json")
        ]
        return max(batches) if batches else None

    async def add(self, project_id: UUID, actor: str, *, path: str, post_ids: list[str]) -> dict:
        """Approve each post as it stands and queue them in this order, after any queued."""

        configured = await slots(self.db, project_id)
        if configured is None or configured["status"] != "active":
            raise ValueError(
                "Set up LinkedIn posting slots in My system first, so Tin knows when to post."
            )
        if not post_ids or len(set(post_ids)) != len(post_ids):
            raise ValueError("Name each post to queue once.")
        rows = await queued(self.db, project_id)
        if len(rows) + len(post_ids) > MAX_QUEUE:
            raise ValueError(f"The queue holds up to {MAX_QUEUE} posts.")
        already = {(row["draft_path"], row["post_id"]) for row in rows}
        published = await self.posts.publications(project_id, actor, path)
        snapshots = []
        for post_id in post_ids:
            if (path, post_id) in already:
                continue
            state = (published.get(post_id) or {}).get("state")
            if state in {"published", "publishing"}:
                raise ValueError(f"Post {post_id} is already on LinkedIn.")
            if state == "uncertain":
                raise ValueError(
                    f"LinkedIn may already have post {post_id}. Check the page before queueing it."
                )
            try:
                snapshots.append(await self.posts.snapshot(project_id, actor, path, post_id))
            except LookupError as exc:
                raise LookupError(f"Post {post_id} isn't in this batch.") from exc
            except ValueError as exc:
                raise ValueError(f"Post {post_id}: {exc}") from exc
        approvals = [
            (await _approve(self.posts, project_id, actor, snapshot), snapshot)
            for snapshot in snapshots
        ]
        async with self.db.pool.acquire() as conn, conn.transaction():
            # Queueing is serialized per project, so positions follow the order asked for.
            await conn.execute(
                "SELECT pg_advisory_xact_lock(hashtextextended($1, 0))",
                f"linkedin-queue:{project_id}",
            )
            last = await conn.fetchval(
                "SELECT coalesce(max(position), 0) FROM linkedin_queue WHERE project_id = $1",
                project_id,
            )
            for offset, (approval_id, snapshot) in enumerate(approvals, 1):
                await conn.execute(
                    APPEND,
                    project_id,
                    last + offset,
                    approval_id,
                    path,
                    snapshot["post_id"],
                    snapshot["fingerprint"],
                    actor,
                )
        return await self.state(project_id, actor)

    async def remove(
        self, project_id: UUID, actor: str, *, path: str | None = None, post_id: str | None = None
    ) -> dict:
        """Take one post out of the queue, or every post when none is named."""

        await self.posts.project(project_id, actor)
        if path and post_id:
            await self.db.pool.execute(REMOVE_POST, project_id, path, post_id)
        elif path or post_id:
            raise ValueError("Name the post's batch and its ID, or neither to empty the queue.")
        else:
            await self.db.pool.execute(
                "DELETE FROM linkedin_queue WHERE project_id = $1", project_id
            )
        return await self.state(project_id, actor)


async def _next(db, posts, project_id: UUID) -> UUID | None:
    """The approval the slot posts: the queue's head, after dropping any it can't post."""

    async def drop(row, summary: str | None) -> None:
        await db.pool.execute(REMOVE_POST, project_id, row["draft_path"], row["post_id"])
        if summary:
            await _event(
                db,
                project_id,
                "linkedin_queue_left",
                {"draft_path": row["draft_path"], "post_id": row["post_id"]},
                summary,
                f"linkedin-queue:{row['approval_id']}:left",
            )

    while (row := await db.pool.fetchrow(HEAD, project_id)) is not None:
        approval = await _approval(db, row["approval_id"])
        if approval is None:
            await drop(row, "A queued LinkedIn post lost its approval, so it left the queue.")
            continue
        if not await db.has_project_access(project_id=project_id, clerk_user_id=approval["actor"]):
            await drop(
                row,
                "The member who queued a LinkedIn post left the project, so it left the queue.",
            )
            continue
        # An earlier slot whose run ended without sending doesn't use the approval up: the
        # next attempt gets its own ID, approved by the same member for the same exact post.
        try:
            approval_id = await posts._approval_id(project_id, row["fingerprint"])
        except ValueError as exc:
            await drop(row, f"A queued LinkedIn post left the queue. {exc}")
            continue
        existing = await db.get_run_by_start_key(
            project_id=project_id, start_idempotency_key=f"linkedin-publish:{approval_id}"
        )
        if existing is not None and existing.status.value == "succeeded":
            await drop(row, None)
            continue
        if existing is not None and existing.status.value in {"failed", "stopped"}:
            # It was sent and Tin never heard back: it may be on the page already.
            await drop(
                row,
                "LinkedIn may already have a queued post, so Tin didn't post it again and it "
                "left the queue. Check the page.",
            )
            continue
        if approval_id != row["approval_id"]:
            from tin_lite.linkedin_posts import save_effect

            await save_effect(db, f"linkedin:approved:{approval_id}", approval)
        return approval_id
    return None


async def dispatch_slot(
    acts, configured, schedule, scheduled_for, occurrence_id: str
) -> dict[str, str]:
    """A posting slot came: start the publish run for the queue's next post, or pass.

    The run starts as the member who queued the post, through the same gate a publish goes
    through, and the scheduled dispatcher runs it. An empty queue passes without a run. A
    retried slot posts the post it took the first time, never the one after it.
    """

    from tin_lite.billing_contracts import BillingError
    from tin_lite.linkedin_posts import KEY as PUBLISH_KEY
    from tin_lite.linkedin_posts import WORKFLOW_ID as PUBLISH_WORKFLOW_ID
    from tin_lite.linkedin_posts import LinkedInPosts, save_effect
    from tin_lite.run_service import WorkflowExecutorUnavailableError, start_workflow_run
    from tin_lite.schedules import next_run_after

    db = acts._db
    project_id = configured.project_id

    async def advance() -> dict[str, str]:
        await db.advance_project_workflow_schedule(
            project_workflow_id=configured.id,
            next_run_at=next_run_after(schedule, scheduled_for),
            expected_settings_revision=configured.settings_revision,
        )
        return {}

    runtime = SimpleNamespace(database=db, storage=acts._storage, integrations=acts._integrations)
    posts = LinkedInPosts(runtime, acts._settings)
    slot_key = f"linkedin:slot:{occurrence_id}"
    taken = await db.get_effect(slot_key)
    if taken is not None and taken.status == "completed":
        approval_id = UUID(taken.result["approval_id"])
    else:
        approval_id = await _next(db, posts, project_id)
        if approval_id is None:
            return await advance()
        approval_id = UUID(
            (await save_effect(db, slot_key, {"approval_id": str(approval_id)}))["approval_id"]
        )
    approval = await _approval(db, approval_id)
    workflow = await db.get_workflow(PUBLISH_WORKFLOW_ID)
    if approval is None or workflow is None:
        if workflow is None:
            logger.warning("LinkedIn publishing is not in the catalog; sync the workflow catalog")
        return await advance()
    try:
        run = await start_workflow_run(
            runtime=runtime,
            settings=acts._settings,
            workflow=workflow,
            project_id=project_id,
            started_by_clerk_user_id=approval["actor"],
            start_idempotency_key=f"linkedin-publish:{approval_id}",
            input_payload={"approval_id": str(approval_id)},
            trigger_source="schedule",
            _prepare_only=True,
            _linkedin_publication=True,
        )
    except (
        BillingError,
        IntegrationError,
        LookupError,
        ValueError,
        WorkflowExecutorUnavailableError,
    ) as exc:
        logger.warning(
            "A LinkedIn posting slot did not start for %s: %s", project_id, type(exc).__name__
        )
        await _event(
            db,
            project_id,
            "linkedin_slot_not_started",
            {"draft_path": approval["path"], "post_id": approval["post_id"]},
            "The posting slot didn't start, so the post stays first in the queue for the next "
            "slot.",
            f"linkedin-slot:{configured.id}:{scheduled_for.isoformat()}:not-started",
        )
        return await advance()
    await advance()
    if run.executor != PUBLISH_KEY or run.status.value not in {"pending", "running"}:
        return {}
    return {
        "run_id": str(run.id),
        "executor": run.executor,
        "temporal_workflow_id": run.temporal_workflow_id,
    }
