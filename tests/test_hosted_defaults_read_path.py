"""Signed-in reads must not queue behind billing account locks; disposable Postgres only."""

import asyncio
import time

from test_billing import ACTOR
from test_billing import billed as billed
from test_procedure_publication import publication_db as publication_db

PROJECTS, WORKSPACES, PARALLEL = 26, 6, 13


async def many_projects(f):
    """One person in 26 projects across 6 workspaces, as a Tin operator is."""
    f.settings.billing_hosted_defaults_enabled = True
    f.settings.billing_welcome_credits_enabled = True
    workspaces = [f.project.workspace_id]
    for index in range(PROJECTS - 1):
        project = await f.db.create_project(name=f"Client {index}", state_repo_id=f"repo-{index}")
        if len(workspaces) < WORKSPACES:
            workspaces.append(project.workspace_id)
            await f.db.pool.execute(
                "UPDATE workspaces SET created_by_clerk_user_id=$2 WHERE id=$1",
                project.workspace_id,
                ACTOR,
            )
            await f.db.pool.execute(
                "INSERT INTO workspace_memberships(workspace_id,clerk_user_id) VALUES($1,$2)",
                project.workspace_id,
                ACTOR,
            )
        else:
            await f.db.pool.execute(
                "UPDATE projects SET workspace_id=$2 WHERE id=$1",
                project.id,
                workspaces[index % WORKSPACES],
            )
        await f.db.grant_project_membership(project_id=project.id, clerk_user_id=ACTOR)
    # The first signed-in request grants the welcome credit and opens each project's policy.
    await f.db.record_tin_user(ACTOR)


async def test_settled_projects_do_not_wait_for_billing_account_locks(billed):
    f = billed
    await many_projects(f)
    policies = await f.db.pool.fetchval("SELECT count(*) FROM billing_project_policies")
    assert policies == PROJECTS
    async with f.db.pool.acquire() as holder, holder.transaction():
        # A payment or another request holds the accounts; a page load must not wait for it.
        await holder.fetch("SELECT 1 FROM billing_accounts FOR UPDATE")
        await asyncio.wait_for(f.db.record_tin_user(ACTOR), timeout=2)


async def test_new_project_still_gets_its_hosted_policy(billed):
    f = billed
    await many_projects(f)
    project = await f.db.create_project(name="Late client", state_repo_id="repo-late")
    await f.db.pool.execute(
        "UPDATE projects SET workspace_id=$2 WHERE id=$1", project.id, f.project.workspace_id
    )
    await f.db.grant_project_membership(project_id=project.id, clerk_user_id=ACTOR)
    await f.db.record_tin_user(ACTOR)
    assert await f.db.pool.fetchval(
        "SELECT true FROM billing_project_policies WHERE project_id=$1", project.id
    )


async def test_parallel_page_requests_timing(billed, capsys):
    f = billed
    await many_projects(f)
    started = time.perf_counter()
    await asyncio.gather(*(f.db.record_tin_user(ACTOR) for _ in range(PARALLEL)))
    elapsed = time.perf_counter() - started
    with capsys.disabled():
        print(f"\n{PARALLEL} parallel signed-in preambles: {elapsed * 1000:.0f} ms")
