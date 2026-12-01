"""LinkedIn posting slots: the posts a project approved, and the times Tin posts them.

A member previews a page post and approves it for the slots instead of publishing it now. That
records the same approval a publish does, for the exact text, images, first comment and page,
and adds the post to `linkedin_up_next`: one row per approved post, in the order they were
approved. Approving more posts never replaces one; each waits its turn. The project's saved
"LinkedIn posting slots" workflow carries the times (Monday, Wednesday and Friday at 9:00 to
start with). When a slot comes, the scheduled dispatcher hands it to `dispatch_slot`, which
starts the ordinary publish run for the oldest approved post, as the member who approved it.

A post that changed since it was approved, lost its approval or whose approver left the project
is taken out and the same slot moves on to the next approved post, so a slot passes only when
nothing approved is left. Nothing posts without an approval that matches the post exactly.

A post that went out, however it was published, leaves the queue. A slot whose post fails to
publish keeps it first in line for the next slot. The day before a slot with nothing approved,
Tin records it once in Activity and Decisions and, when the project has a Slack channel for the
slots, says so there (`nudge_empty_slots`). Approvals that never reached the queue (the old
one-post table replaced them, or their approver left) are kept in `linkedin_unqueued_approvals`
and shown in Decisions to approve again; Tin never posts them on its own. See
docs/linkedin-posting.md.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5
from zoneinfo import ZoneInfo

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
    "weekdays": ["monday", "wednesday", "friday"],
    "local_time": "09:00",
}
PRESENTATION = WorkflowDiagram(
    direction="TD",
    nodes=(
        DiagramNode("slot", "wait", "A posting slot comes", "the days and time you saved"),
        DiagramNode("pick", "gate", "The oldest approved post", "approved from its preview"),
        DiagramNode("check", "step", "Check it hasn't changed", "text, images, comment, page"),
        DiagramNode("skip", "step", "Take it out", "changed, or its approver left"),
        DiagramNode("publish", "surface", "Post it on LinkedIn", "with its first comment"),
        DiagramNode("pass", "ghost", "Nothing approved", "the slot passes, nothing runs"),
    ),
    edges=(
        DiagramEdge("slot", "pick"),
        DiagramEdge("pick", "check", "signal", "when a post is approved"),
        DiagramEdge("check", "publish"),
        DiagramEdge("check", "skip", "signal", "if it changed"),
        DiagramEdge("skip", "pick", "signal", "the next approved post"),
        DiagramEdge("slot", "pass", "signal", "if nothing is approved"),
    ),
)
# How long before an empty slot Tin asks for an approval.
NOTICE_BEFORE = timedelta(hours=24)
# A runaway guard: how many changed posts one slot takes out before it gives up.
MAX_SKIPPED = 50
MAX_UNQUEUED = 20
NUDGE_LOOP_SECONDS = 600

QUEUE = """
SELECT approval_id, draft_path, post_id, fingerprint, picked_by_clerk_user_id, picked_at,
       approved_at
FROM linkedin_up_next WHERE project_id = $1
ORDER BY approved_at, seq
"""
HEAD = QUEUE + " LIMIT 1"
# One row per post. Approving the same version again keeps its place; approving a changed
# version takes the newer approval to the back of the queue.
APPROVE = """
INSERT INTO linkedin_up_next (
  project_id, approval_id, draft_path, post_id, fingerprint, picked_by_clerk_user_id
) VALUES ($1, $2, $3, $4, $5, $6)
ON CONFLICT (project_id, draft_path, post_id) DO UPDATE SET
  approval_id = EXCLUDED.approval_id, fingerprint = EXCLUDED.fingerprint,
  picked_by_clerk_user_id = EXCLUDED.picked_by_clerk_user_id, picked_at = now(),
  approved_at = clock_timestamp(), seq = DEFAULT
WHERE linkedin_up_next.fingerprint <> EXCLUDED.fingerprint
"""
REMOVE = "DELETE FROM linkedin_up_next WHERE project_id = $1 AND approval_id = $2"
REMOVE_POST = (
    "DELETE FROM linkedin_up_next WHERE project_id = $1 AND draft_path = $2 AND post_id = $3"
)
UNQUEUED = """
SELECT draft_path, post_id, approval_id, fingerprint, approved_by_clerk_user_id, approved_at,
       reason
FROM linkedin_unqueued_approvals WHERE project_id = $1
ORDER BY approved_at
LIMIT $2
"""
RECORD_UNQUEUED = """
INSERT INTO linkedin_unqueued_approvals (
  project_id, draft_path, post_id, approval_id, fingerprint, approved_by_clerk_user_id,
  approved_at, reason
) VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
ON CONFLICT (project_id, draft_path, post_id) DO UPDATE SET
  approval_id = EXCLUDED.approval_id, fingerprint = EXCLUDED.fingerprint,
  approved_by_clerk_user_id = EXCLUDED.approved_by_clerk_user_id,
  approved_at = EXCLUDED.approved_at, reason = EXCLUDED.reason, recorded_at = now()
"""
FORGET_UNQUEUED = (
    "DELETE FROM linkedin_unqueued_approvals "
    "WHERE project_id = $1 AND draft_path = $2 AND post_id = $3"
)
SLOTS = """
SELECT id, name, schedule, next_run_at, status, summary_destinations FROM project_workflows
WHERE project_id = $1 AND workflow_id = $2 AND status <> 'archived'
ORDER BY created_at, id
LIMIT 1
"""
DUE_SOON = """
SELECT id, project_id, schedule, next_run_at, summary_destinations FROM project_workflows
WHERE workflow_id = $1 AND status = 'active' AND next_run_at BETWEEN $2 AND $3
"""
EVENT = """
INSERT INTO activity_events (project_id, event_type, details, summary, audience, dedupe_key)
VALUES ($1, $2, $3::jsonb, $4, 'product', $5)
ON CONFLICT (dedupe_key) WHERE dedupe_key IS NOT NULL DO NOTHING
RETURNING id
"""


def _title(text: str) -> str:
    line = next((part.strip() for part in text.splitlines() if part.strip()), "")
    return line if len(line) <= 120 else f"{line[:119].rstrip()}…"


async def queue(db, project_id: UUID):
    """Every approved post waiting for a slot, oldest approval first."""

    return await db.pool.fetch(QUEUE, project_id)


async def up_next(db, project_id: UUID):
    """The post the next slot posts: the oldest approved one."""

    return await db.pool.fetchrow(HEAD, project_id)


async def clear_posted(db, project_id: UUID, path: str, post_id: str) -> None:
    """A post that went out waits for no slot, whether a slot or a member published it."""

    await db.pool.execute(REMOVE_POST, project_id, path, post_id)
    await db.pool.execute(FORGET_UNQUEUED, project_id, path, post_id)


async def clear_changed(db, project_id: UUID, path: str, before: dict, after: dict) -> None:
    """Take every approved post out of the queue that a saved edit changed.

    The slot checks the exact snapshot again before posting; this makes the reader say so as
    soon as the edit is saved. Only the changed posts leave; the rest keep their places.
    """

    fields = ("text", "target", "attachments", "first_comment")
    old_posts = {post["id"]: post for post in before.get("posts", [])}
    new_posts = {post["id"]: post for post in after.get("posts", [])}

    def changed(post_id: str) -> bool:
        old, new = old_posts.get(post_id), new_posts.get(post_id)
        return old is None or new is None or any(old.get(f) != new.get(f) for f in fields)

    for row in await queue(db, project_id):
        if row["draft_path"] != path or not changed(row["post_id"]):
            continue
        await db.pool.execute(REMOVE, project_id, row["approval_id"])
        await _event(
            db,
            project_id,
            "linkedin_up_next_changed",
            {"draft_path": path, "post_id": row["post_id"]},
            "An approved post changed after it was approved, so it won't be posted. Approve "
            "it again to put it back in the queue.",
            f"linkedin-up-next:{row['approval_id']}:changed",
        )
    for row in await db.pool.fetch(UNQUEUED, project_id, MAX_UNQUEUED):
        if row["draft_path"] == path and changed(row["post_id"]):
            await db.pool.execute(FORGET_UNQUEUED, project_id, path, row["post_id"])


async def _event(db, project_id, kind, details, summary, dedupe_key) -> bool:
    """Record one Activity line; False when the same line was already recorded."""

    inserted = await db.pool.fetchval(
        EVENT, project_id, kind, json.dumps(details), summary, dedupe_key
    )
    return inserted is not None


async def _approval(db, approval_id) -> dict:
    receipt = await db.get_effect(f"linkedin:approved:{approval_id}")
    return receipt.result if receipt and receipt.status == "completed" else {}


async def queue_titles(db, project_id: UUID) -> list[str]:
    """The first line of each approved post, in the order the slots post them."""

    titles = []
    for row in await queue(db, project_id):
        approval = await _approval(db, row["approval_id"])
        titles.append(_title(approval.get("text", "")) or "an approved post")
    return titles


async def up_next_title(db, project_id: UUID) -> str | None:
    """The first line of the post the next slot posts."""

    titles = await queue_titles(db, project_id)
    return titles[0] if titles else None


async def slots(db, project_id: UUID):
    """The project's posting slots: the saved workflow that carries their times."""

    return await db.pool.fetchrow(SLOTS, project_id, WORKFLOW_ID)


def _schedule(value) -> dict:
    if isinstance(value, str):
        value = json.loads(value)
    return value or {}


def _slots_view(row) -> dict | None:
    if row is None:
        return None
    return {
        "project_workflow_id": str(row["id"]),
        "name": row["name"],
        "status": row["status"],
        "schedule": _schedule(row["schedule"]),
        "next_at": row["next_run_at"].isoformat() if row["next_run_at"] else None,
    }


def slot_times(slot: dict | None, count: int) -> list[datetime]:
    """The next `count` times the slots post, from the next one on; none while paused."""

    from tin_lite.schedules import WorkflowSchedule, next_run_after

    if slot is None or slot["status"] != "active" or not slot["next_at"] or count < 1:
        return []
    times = [datetime.fromisoformat(slot["next_at"])]
    try:
        schedule = WorkflowSchedule.model_validate(slot["schedule"])
    except ValueError:
        return times
    while len(times) < count:
        later = next_run_after(schedule, times[-1])
        if later is None:
            break
        times.append(later)
    return times


def _local(at: datetime, timezone: str | None) -> str:
    """'Wednesday 9:00' in the slots' own time zone."""

    try:
        local = at.astimezone(ZoneInfo(timezone)) if timezone else at
    except (ValueError, KeyError):
        local = at
    return f"{local:%A} {local.hour}:{local:%M}"


class UpNext:
    """Approving previewed posts for the slots, taking them out, and what readers show."""

    def __init__(self, posts) -> None:
        self.posts = posts
        self.db = posts.db

    async def state(self, project_id: UUID, actor: str) -> dict[str, Any]:
        project = await self.posts.project(project_id, actor)
        rows = await queue(self.db, project_id)
        slot = _slots_view(await slots(self.db, project_id))
        # Where "Pick a post" opens: the newest batch, when the project has slots to pick for.
        batch = await self._newest(project) if slot is not None else None
        times = slot_times(slot, len(rows) + 1)
        if slot is not None:
            # When a post approved now would go out: after every post already approved.
            slot["next_free_at"] = times[len(rows)].isoformat() if len(times) > len(rows) else None
        entries = []
        for index, row in enumerate(rows):
            approval = await _approval(self.db, row["approval_id"])
            account = approval.get("account") or {}
            entries.append(
                {
                    "path": row["draft_path"],
                    "post_id": row["post_id"],
                    "position": index + 1,
                    "title": _title(approval.get("text", "")),
                    "account": {key: account.get(key) for key in ("urn", "kind", "name")},
                    "slot_at": times[index].isoformat() if index < len(times) else None,
                    "approved_at": row["approved_at"].isoformat(),
                    "picked_at": row["picked_at"].isoformat(),
                    "picked_by_you": row["picked_by_clerk_user_id"] == actor,
                }
            )
        return {
            "up_next": entries[0] if entries else None,
            "queue": entries,
            "slots": slot,
            "batch": batch,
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

    async def _require_slots(self, project_id: UUID) -> None:
        configured = await slots(self.db, project_id)
        if configured is None or configured["status"] != "active":
            raise ValueError(
                "Set up LinkedIn posting slots in My system first, so Tin knows when to post it."
            )

    async def _queue(self, project_id, actor, approval_id, approval) -> None:
        await self.db.pool.execute(
            APPROVE,
            project_id,
            approval_id,
            approval["path"],
            approval["post_id"],
            approval["fingerprint"],
            actor,
        )
        # Approved again: whatever approval of this post was waiting in Decisions is settled.
        await self.db.pool.execute(
            FORGET_UNQUEUED, project_id, approval["path"], approval["post_id"]
        )

    async def pick(self, project_id: UUID, actor: str, *, preview_token, request_id) -> dict:
        """Approve the previewed post and add it to the queue for the next free slot."""

        await self._require_slots(project_id)
        approval_id, approval = await self.posts.approve(
            project_id, actor, preview_token=preview_token, request_id=request_id
        )
        if approval.get("account", {}).get("kind") != "organization":
            raise ValueError("Posting slots post as a page. Choose the page to post as.")
        await self._queue(project_id, actor, approval_id, approval)
        return await self.state(project_id, actor)

    async def approve_many(
        self, project_id: UUID, actor: str, *, preview_tokens: list, request_id
    ) -> dict:
        """Approve several previewed posts in the order given and queue each for a slot.

        Every preview is checked before anything is approved, so a wrong token or a profile
        post approves nothing. Each post gets its own approval, keyed from `request_id` and its
        place in the list, so retrying the same call never approves twice.
        """

        if not preview_tokens:
            raise ValueError("Preview at least one post to approve.")
        if len(preview_tokens) > 12:
            raise ValueError("Approve at most twelve posts at once.")
        tokens = [str(UUID(str(token))) for token in preview_tokens]
        if len(set(tokens)) != len(tokens):
            raise ValueError("Each post appears once in an approval.")
        await self.posts.project(project_id, actor)
        await self._require_slots(project_id)
        for index, token in enumerate(tokens, start=1):
            saved = await self.db.get_effect(f"linkedin:preview:{token}")
            value = saved.result if saved and saved.status == "completed" else None
            if not value or value.get("project_id") != str(project_id):
                raise ValueError(f"Post {index}: preview this project's post first.")
            if (value.get("account") or {}).get("kind") != "organization":
                raise ValueError(
                    f"Post {index}: posting slots post as a page. Choose the page to post as."
                )
        for index, token in enumerate(tokens):
            each = uuid5(NAMESPACE_URL, f"tin-linkedin-approve:{UUID(str(request_id))}:{index}")
            approval_id, approval = await self.posts.approve(
                project_id, actor, preview_token=token, request_id=each
            )
            await self._queue(project_id, actor, approval_id, approval)
        return await self.state(project_id, actor)

    async def clear(
        self, project_id: UUID, actor: str, *, path: str | None = None, post_id: str | None = None
    ) -> dict:
        """Take one post out of the queue (the first in line when none is named). Naming a
        post also lets go of an approval of it that waits in Decisions."""

        await self.posts.project(project_id, actor)
        if path and post_id:
            await self.db.pool.execute(REMOVE_POST, project_id, path, post_id)
            await self.db.pool.execute(FORGET_UNQUEUED, project_id, path, post_id)
        else:
            row = await up_next(self.db, project_id)
            if row is not None:
                await self.db.pool.execute(REMOVE, project_id, row["approval_id"])
        return await self.state(project_id, actor)

    async def notice(self, project_id: UUID, actor: str, *, now: datetime | None = None):
        """The Decision the day before a slot with nothing approved, or None.

        Worked out on read; the scheduled check (`nudge_empty_slots`) records the same slot
        once in Activity and Slack. It says how many posts are ready to approve, or that the
        newest batch is still waiting for its cards.
        """

        now = now or datetime.now(UTC)
        state = await self.state(project_id, actor)
        slot = state["slots"]
        if state["queue"] or slot is None or slot["status"] != "active":
            return None
        if not slot["next_at"]:
            return None
        at = datetime.fromisoformat(slot["next_at"])
        if not now <= at <= now + NOTICE_BEFORE:
            return None
        ready, waiting, newest = await self._batches(project_id)
        return {
            "id": f"linkedin-slot:{slot['project_workflow_id']}:{at.isoformat()}",
            "slot_at": at.isoformat(),
            "timezone": (slot["schedule"] or {}).get("timezone"),
            "schedule": slot["schedule"],
            "ready": ready,
            "waiting_for_cards": waiting,
            "path": newest,
        }

    async def unqueued(self, project_id: UUID, actor: str) -> list[dict]:
        """Approved posts that never reached the queue and still match their approval.

        Decisions shows each for the client to approve again (preview, then approve) or let
        go (`clear` naming the post). Tin never posts one on its own.
        """

        await self.posts.project(project_id, actor)
        found = []
        for row in await self.db.pool.fetch(UNQUEUED, project_id, MAX_UNQUEUED):
            try:
                current = await self.posts.snapshot(
                    project_id, actor, row["draft_path"], row["post_id"]
                )
            except (IntegrationError, LookupError, ValueError):
                continue
            if current["fingerprint"] != row["fingerprint"]:
                continue
            approval = await _approval(self.db, row["approval_id"])
            found.append(
                {
                    "path": row["draft_path"],
                    "post_id": row["post_id"],
                    "title": _title(approval.get("text", "") or current["text"]),
                    "account": {
                        key: current["account"].get(key) for key in ("urn", "kind", "name")
                    },
                    "approved_at": row["approved_at"].isoformat(),
                    "approved_by_you": row["approved_by_clerk_user_id"] == actor,
                    "reason": row["reason"],
                }
            )
        return found

    async def _batches(self, project_id: UUID) -> tuple[int, int, str | None]:
        """Unposted posts in the project's LinkedIn batches: ready to approve, or still
        waiting for an image, and the newest batch's path."""

        from tin_lite.linkedin_posts import KEY as PUBLISH_KEY
        from tin_lite.linkedin_posts import MAX_DRAFT_BYTES, validate_draft

        project = await self.db.get_project(project_id)
        paths, revision = await self.posts.storage.list_canonical_files(
            repo_id=project.state_repo_id, branch=project.canonical_branch
        )
        batches = sorted(
            (
                path
                for path in paths
                if path.startswith("social/linkedin/drafts/") and path.endswith(".json")
            ),
            reverse=True,
        )[:6]
        published = {
            (row["path"], row["post_id"])
            for row in await self.db.pool.fetch(
                """
                SELECT a.result->>'path' AS path, a.result->>'post_id' AS post_id
                FROM workflow_runs r JOIN effect_receipts a
                  ON a.execution_key = 'linkedin:approved:' || (r.input->>'approval_id')
                WHERE r.project_id = $1 AND r.executor = $2 AND r.status = 'succeeded'
                """,
                project_id,
                PUBLISH_KEY,
            )
        }
        ready = waiting = 0
        for path in batches:
            raw = await self.posts.storage.read_bounded_project_file(
                repo_id=project.state_repo_id,
                commit_sha=revision,
                path=path,
                max_bytes=MAX_DRAFT_BYTES,
            )
            try:
                draft = validate_draft(raw) if raw is not None else {"posts": []}
            except ValueError:
                continue
            for post in draft["posts"]:
                if (path, post["id"]) in published:
                    continue
                if post["readiness"] == "ready" and not post["missing_assets"]:
                    ready += 1
                else:
                    waiting += 1
        return ready, waiting, batches[0] if batches else None


async def dispatch_slot(acts, configured, schedule, scheduled_for) -> dict[str, str]:
    """A posting slot came: start the publish run for the oldest approved post, or pass.

    The run starts as the member who approved the post, through the same gate a publish
    goes through, and the scheduled dispatcher runs it. A post that can't go out as approved
    (changed, approval lost, approver left, already posted or possibly posted) leaves the queue
    and the same slot tries the next approved post. The slot passes, creating no run, only
    when nothing approved is left.
    """

    from tin_lite.billing_contracts import BillingError
    from tin_lite.linkedin_posts import KEY as PUBLISH_KEY
    from tin_lite.linkedin_posts import WORKFLOW_ID as PUBLISH_WORKFLOW_ID
    from tin_lite.linkedin_posts import LinkedInPosts, save_effect
    from tin_lite.run_service import WorkflowExecutorUnavailableError, start_workflow_run
    from tin_lite.schedules import next_run_after

    db = acts._db
    project_id = configured.project_id
    runtime = SimpleNamespace(database=db, storage=acts._storage, integrations=acts._integrations)
    posts = LinkedInPosts(runtime, acts._settings)

    async def advance() -> dict[str, str]:
        await db.advance_project_workflow_schedule(
            project_workflow_id=configured.id,
            next_run_at=next_run_after(schedule, scheduled_for),
            expected_settings_revision=configured.settings_revision,
        )
        return {}

    async def leave(row, kind: str, summary: str) -> None:
        await db.pool.execute(REMOVE, project_id, row["approval_id"])
        await _event(
            db,
            project_id,
            kind,
            {"draft_path": row["draft_path"], "post_id": row["post_id"]},
            summary,
            f"linkedin-up-next:{row['approval_id']}:{kind}",
        )

    async def attempt(row) -> dict[str, str] | None:
        """Start this post's publish run and return the slot's answer, or take the post out
        and return None so the slot moves on to the next one."""

        approval = await _approval(db, row["approval_id"]) or None
        if approval is None:
            await leave(row, "linkedin_up_next_changed", "An approved post lost its approval.")
            return None
        actor = approval["actor"]
        if not await db.has_project_access(project_id=project_id, clerk_user_id=actor):
            await leave(
                row,
                "linkedin_up_next_changed",
                "The member who approved a post left the project, so it waits in Decisions "
                "for someone to approve it again.",
            )
            # Still a post the client wanted: Decisions asks another member to confirm it.
            await db.pool.execute(
                RECORD_UNQUEUED,
                project_id,
                row["draft_path"],
                row["post_id"],
                row["approval_id"],
                row["fingerprint"],
                actor,
                row["approved_at"],
                "approver_left",
            )
            return None
        try:
            current = await posts.snapshot(project_id, actor, row["draft_path"], row["post_id"])
        except IntegrationError:
            # LinkedIn posting needs reconnecting. The publish run fails saying so, where the
            # founder sees it, and the post stays first in line for the next slot.
            current = None
        except (LookupError, ValueError):
            current = {"fingerprint": None}
        # Nothing posts without an approval of exactly this post.
        if current is not None and current["fingerprint"] != row["fingerprint"]:
            await leave(
                row,
                "linkedin_up_next_changed",
                "An approved post changed after it was approved, so the slot posted the next "
                "approved post instead. Approve it again to put it back in the queue.",
            )
            return None
        # An earlier slot whose run ended without sending doesn't use the approval up: the next
        # attempt gets its own ID, approved by the same member for the same exact post.
        approval_id = await posts._approval_id(project_id, row["fingerprint"])
        if approval_id != row["approval_id"]:
            await save_effect(db, f"linkedin:approved:{approval_id}", approval)
        start_key = f"linkedin-publish:{approval_id}"
        existing = await db.get_run_by_start_key(
            project_id=project_id, start_idempotency_key=start_key
        )
        if existing is not None and existing.status.value == "succeeded":
            await leave(row, "linkedin_up_next_posted", "An approved post was already posted.")
            return None
        if existing is not None and existing.status.value in {"failed", "stopped"}:
            # It was sent and Tin never heard back: it may be on the page already.
            await leave(
                row,
                "linkedin_up_next_uncertain",
                "LinkedIn may already have an approved post, so Tin didn't post it again. "
                "Check the page.",
            )
            return None
        workflow = await db.get_workflow(PUBLISH_WORKFLOW_ID)
        if workflow is None:
            logger.warning("LinkedIn publishing is not in the catalog; sync the workflow catalog")
            return await advance()
        try:
            run = await start_workflow_run(
                runtime=runtime,
                settings=acts._settings,
                workflow=workflow,
                project_id=project_id,
                started_by_clerk_user_id=actor,
                start_idempotency_key=start_key,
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
                {"draft_path": row["draft_path"], "post_id": row["post_id"]},
                "The posting slot didn't start, so the post stays first in line for the next slot.",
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

    for _ in range(MAX_SKIPPED):
        row = await up_next(db, project_id)
        if row is None:
            return await advance()
        answer = await attempt(row)
        if answer is not None:
            return answer
    return await advance()


def _nudge_text(at: datetime, timezone: str | None, ready: int, link: str) -> str:
    when = _local(at, timezone)
    zone = f" ({timezone})" if timezone else ""
    if ready:
        count = "One post is" if ready == 1 else f"{ready} posts are"
        rest = f"{count} ready to approve. Approve one in Tin, or the slot passes."
    else:
        rest = "No post is ready to approve yet, so the slot passes unless one is."
    return f"Nothing is approved for the LinkedIn post on {when}{zone}. {rest} {link}"


async def _slack_destinations(runtime, settings, row) -> list[tuple[UUID, str]]:
    """Where the empty-slot message goes: the Slack channels saved on the slots workflow
    (the project's own Slack), else the channel Tin shares with a managed client."""

    from tin_lite import rb2b_slack

    saved = row["summary_destinations"]
    if isinstance(saved, str):
        saved = json.loads(saved)
    channels = [
        (row["project_id"], item["channel_id"])
        for item in saved or []
        if isinstance(item, dict) and item.get("channel_id")
    ]
    if channels:
        return channels
    shared = await rb2b_slack.destination(runtime.database, settings, row["project_id"])
    return [(shared.slack_project_id, shared.channel_id)] if shared else []


async def nudge_empty_slots(runtime, settings, *, now: datetime | None = None) -> int:
    """The day before a slot with nothing approved: one Activity line, and one Slack post.

    The Activity line's dedupe key (`linkedin-slot:{workflow}:{at}:empty`) makes each slot's
    nudge happen once, however many passes or processes see it; Slack is posted only by the
    pass that recorded it, so a lost answer is never posted again. Returns how many slots it
    nudged.
    """

    from tin_lite.linkedin_posts import LinkedInPosts
    from tin_lite.product_urls import dashboard_url

    db = runtime.database
    now = now or datetime.now(UTC)
    nudged = 0
    for row in await db.pool.fetch(DUE_SOON, WORKFLOW_ID, now, now + NOTICE_BEFORE):
        project_id = row["project_id"]
        if await up_next(db, project_id) is not None:
            continue
        at = row["next_run_at"]
        timezone = _schedule(row["schedule"]).get("timezone")
        try:
            ready, _, _ = await UpNext(LinkedInPosts(runtime, settings))._batches(project_id)
        except Exception:  # noqa: BLE001 - the count is a courtesy; the nudge still goes out
            ready = 0
        link = f"{dashboard_url(settings)}/decisions?project={project_id}"
        text = _nudge_text(at, timezone, ready, link)
        if not await _event(
            db,
            project_id,
            "linkedin_slot_empty",
            {"slot_at": at.isoformat(), "ready": ready},
            text.removesuffix(f" {link}"),
            f"linkedin-slot:{row['id']}:{at.isoformat()}:empty",
        ):
            continue
        nudged += 1
        blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": _slack_escape(text)}}]
        for poster, channel in await _slack_destinations(runtime, settings, row):
            try:
                await runtime.integrations.slack.post(
                    poster, channel_id=channel, text=text, blocks=blocks
                )
            except IntegrationError as exc:
                logger.warning(
                    "The empty LinkedIn slot message was not posted for %s: %s",
                    project_id,
                    type(exc).__name__,
                )
    return nudged


def _slack_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


async def nudge_loop(runtime, settings) -> None:
    while True:
        try:
            await nudge_empty_slots(runtime, settings)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - one bad pass never stops the next
            logger.exception("Empty LinkedIn slots could not be checked this time.")
        await asyncio.sleep(NUDGE_LOOP_SECONDS)
