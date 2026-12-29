"""Managed clients and their scheduled runs, for the ops alert tests (synthetic rows)."""

from __future__ import annotations

from intel_fixtures import project, run


async def client(db, name, position=0):
    project_id = await project(db, name)
    await db.pool.execute(
        "INSERT INTO work_clients (project_id, slug, name, position) VALUES ($1, $2, $3, $4)",
        project_id,
        name.lower(),
        name,
        position,
    )
    return project_id


async def scheduled(db, project_id, key, at, *, status="succeeded", inputs=None, retry_of=None):
    run_id = await run(db, project_id, key, status=status, inputs=inputs)
    await db.pool.execute(
        """UPDATE workflow_runs SET created_at = $2::timestamptz,
               scheduled_for = CASE WHEN $3::uuid IS NULL THEN $2::timestamptz END,
               finished_at = CASE WHEN $4 THEN $2::timestamptz + interval '20 minutes' END,
               retry_of_run_id = $3::uuid,
               start_idempotency_key = 'auto-retry:' || $3::uuid::text
           WHERE id = $1""",
        run_id,
        at,
        retry_of,
        status in ("succeeded", "failed"),
    )
    return run_id
