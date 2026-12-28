"""Publish a CRM run's report file once, and project the run's one line."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from tin_lite.organic_audit_publication import publish_artifacts

MAX_BYTES = 64_000


async def publish_report(
    db: Any,
    storage: Any,
    run: Any,
    *,
    key: str,
    prefix: str,
    path: str,
    report: str,
    summary: str,
    validate: Callable[..., Awaitable[Any]],
) -> None:
    """Write `path` as the run's result. `validate(run_id, conn=)` refuses a run that ended.

    `prefix` names the run's two receipts, so a retried publication reuses the first commit.
    """

    project = await db.get_project(run.project_id)
    name = path.rsplit("/", 1)[-1]
    effect = f"{run.id}:{prefix}:files"
    async with db.effect_lock(effect, key) as (conn, receipt):
        if receipt and receipt.status == "completed":
            publication = receipt.result
        else:
            if receipt is None:
                await db.start_effect(conn, execution_key=effect, operation=key)
            async with db.project_state_lock(conn, project.id):

                async def save_intent(value):
                    await db.save_publication_intent(conn, execution_key=effect, intent=value)

                async def validate_active():
                    await validate(run.id, conn=conn)

                revision = await publish_artifacts(
                    storage=storage,
                    repo_id=project.state_repo_id,
                    branch=project.canonical_branch,
                    documents={path: report.encode()},
                    paths={name: path},
                    limits={name: MAX_BYTES},
                    message=f"{key} {run.id} [{effect}]",
                    intent=(receipt.result or {}).get("publication") if receipt else None,
                    save_intent=save_intent,
                    validate_active=validate_active,
                    replaceable=frozenset({path}),
                )
            publication = {
                "canonical_commit_sha": revision,
                "summary": summary,
                "at": datetime.now(UTC).isoformat(),
            }
            await db.complete_effect(conn, execution_key=effect, result=publication)
    projection = f"{run.id}:{prefix}:projection"
    async with db.effect_lock(projection, key) as (conn, saved):
        if saved and saved.status == "completed":
            return
        await db.start_effect(conn, execution_key=projection, operation=key)
        sha = publication["canonical_commit_sha"]
        await db._complete_readonly_report_projection(
            conn,
            execution_key=projection,
            run_id=run.id,
            canonical_commit_sha=sha,
            artifact_path=path,
            artifact_ref=f"code.storage://{project.state_repo_id}@{sha}/{path}",
            summary=publication["summary"],
            workflow_key=key,
        )
