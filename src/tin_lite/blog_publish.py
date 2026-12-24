"""Publishing a blog post without a review.

`content.blog_post` always opens a pull request. A project that wants no review of each post
saves the workflow with `delivery: main`; Tin then merges that pull request itself once the
site's own build passes, under the rules `website.change` merges by (required checks, a
passing deploy preview or CI, never a protected page, never a branch that changed after Tin
opened it). One rule differs: where the repository's rulesets let Tin's app bypass them, a
missing review doesn't hold the post (`bypass_verdict`). The choice is the saved run input a
project member made, read from Postgres; a project file or the agent can't make it. Anything
short of a clean merge leaves the pull request open with the reason, and the post's run still
succeeds.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from tin_lite.blog_share import post_url
from tin_lite.content_repository_delivery import (
    REQUIRED_CHECKS_READY,
    _merge_when_clean,
    saved_manifest,
)

MERGE_OPERATION = "blog_post_merge_v1"
PULL_REQUEST, MAIN = "pull_request", "main"


def merge_key(run_id) -> str:
    return f"blog-post:{run_id}:merge"


def asked(run) -> bool:
    """Whether this run's saved input asks Tin to merge the post into the default branch."""
    return (getattr(run, "input", None) or {}).get("delivery") == MAIN


async def merge_result(database, run_id) -> dict[str, Any] | None:
    """The recorded outcome of a run's merge, if it has one."""
    receipt = await database.get_effect(merge_key(run_id))
    if receipt and receipt.status == "completed" and receipt.result:
        return receipt.result
    return None


async def publish(*, database, storage, integrations, run, sleep=None, clock=None):
    """Merge the run's pull request when its saved input asks for it, or say why it stays
    open. Returns None when the run didn't ask or opened no pull request. Recorded once."""
    if not asked(run):
        return None
    publication = await database.get_effect(f"{run.id}:procedure_canonical_commit")
    published = (publication.result or {}) if publication else {}
    if (
        not publication
        or publication.status != "completed"
        or not published.get("external_url")
        or type(published.get("pull_request_number")) is not int
    ):
        return None
    key = merge_key(run.id)
    sleep = sleep or asyncio.sleep
    clock = clock or (lambda: datetime.now(UTC))
    async with database.effect_lock(key, MERGE_OPERATION) as (conn, receipt):
        if receipt and receipt.status == "completed":
            return receipt.result
        await database.start_effect(conn, execution_key=key, operation=MERGE_OPERATION)
        try:
            number = published["pull_request_number"]
            manifest = await saved_manifest(database, storage, run)
            result = {
                "pull_request": published["external_url"],
                "number": number,
                # Where the post will be, for the check that it got there (ops_checks.BlogPosts).
                "post_url": post_url(manifest.get("body")),
                **await _decide(
                    database=database,
                    integrations=integrations,
                    run=run,
                    manifest=manifest,
                    number=number,
                    branch=published.get("pull_request_branch"),
                    sleep=sleep,
                    clock=clock,
                ),
            }
            if result["status"] == "merged":
                event, summary = (
                    "blog_post_merged",
                    f"Tin merged PR #{number} into {manifest['default_branch']}."
                    if result.get("merged_by") == "tin"
                    else f"PR #{number} was merged into {manifest['default_branch']}.",
                )
            else:
                event, summary = "blog_post_left_open", f"PR #{number} is open. {result['reason']}"
            async with conn.transaction():
                await database.complete_effect(conn, execution_key=key, result=result)
                await database.add_activity(
                    conn=conn,
                    run_id=run.id,
                    event_type=event,
                    audience="product",
                    summary=summary,
                    details={
                        "kind": "runs",
                        "external_url": result.get("url") or published["external_url"],
                        "external_label": f"View PR #{number}",
                    },
                    dedupe_key=f"{key}:{event}",
                )
            return result
        except Exception:
            await database.fail_effect(
                conn,
                execution_key=key,
                error_message="Tin could not confirm the merge. The pull request is unchanged.",
            )
            raise


async def _decide(*, database, integrations, run, manifest, number, branch, sleep, clock):
    from tin_lite import website_change
    from tin_lite.integrations import IntegrationError

    setting = await website_change.project_protected_paths(database.pool, project_id=run.project_id)
    for item in manifest["files"]:
        root = website_change.file_protected(item["path"], setting["effective"])
        if root:
            return {
                "status": "left_open",
                "reason": f"It changes {item['path']}, part of your protected page {root}, "
                "so it waits for your review.",
            }
    try:
        binding = await integrations.github_repository_binding(
            project_id=run.project_id, expected_repository=manifest["repository"]
        )
    except IntegrationError as exc:
        return {"status": "left_open", "reason": f"{str(exc).rstrip('.')}, so Tin left it open."}
    if binding.default_branch != manifest["default_branch"]:
        return {
            "status": "left_open",
            "reason": "Your repository's default branch changed after Tin opened it.",
        }
    source = {"binding": {**asdict(binding), "connection_id": str(binding.connection_id)}}
    return await _merge_when_clean(
        integrations=integrations,
        run=run,
        source=source,
        manifest=manifest,
        new_paths=(),
        number=number,
        branch=branch,
        sleep=sleep,
        clock=clock,
        ready=REQUIRED_CHECKS_READY,
        record_state=True,
        # The client asked for no review of each post, so a missing one is no reason to stop
        # where the repository lets Tin's app past its rules.
        use_bypass=True,
    )
