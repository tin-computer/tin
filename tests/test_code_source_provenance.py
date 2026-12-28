"""Legacy source receipts remain readable without source-choice presentation."""

import json
from uuid import uuid4

import httpx
from test_code_evidence import fixture, start
from test_private_workflows import app, mcp, structured
from test_procedure_publication import publication_db as publication_db

from tin_lite import code_article_sources, code_evidence


async def test_legacy_code_source_still_runs_and_projects_provenance(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, dynamic=True)
    run = await start(f)
    server = mcp(f, monkeypatch)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app(f)), base_url="https://tin.test"
    ) as client:
        run_view = await client.get(f"/api/workflows/runs/{run.id}")
        selected = run_view.json()["selected_sources"]["posts"]
        assert selected["run_id"] == str(f.posts.id)
        assert selected["revision"] == f.posts.canonical_commit_sha
        assert "content" not in selected and "publication_checkpoint" not in selected
        assert selected["read_url"].endswith(f"/document/{f.posts.id}?project={f.project.id}")
        retired = await client.get(
            f"/api/projects/{f.project.id}/workflow-sources/{f.evidence_workflow.id}"
        )
        assert retired.status_code == 404
    mcp_run = structured(await server.call_tool("get_run", {"run_id": str(run.id)}))
    assert mcp_run["selected_sources"]["posts"] == selected
    contract = structured(
        await server.call_tool(
            "get_workflow",
            {
                "project_id": str(f.project.id),
                "workflow_id": str(f.evidence_workflow.id),
            },
        )
    )
    assert "sources" not in contract.get("preparation", {})


async def _copy_run(db, run, *, project_id=None):
    """Another finished code run with no receipts of its own."""
    run_id = uuid4()
    await db.pool.execute(
        """INSERT INTO workflow_runs (id, project_id, workflow_id, executor,
               definition_commit_sha, temporal_workflow_id, thread_id, generation,
               fencing_token, status, input)
           SELECT $2, COALESCE($3, project_id), workflow_id, executor, definition_commit_sha,
               $2::uuid::text, $2::uuid::text, 1, 1, 'succeeded', input
           FROM workflow_runs WHERE id = $1""",
        run.id,
        run_id,
        project_id,
    )
    return run_id


async def _receipt(db, module, run_id, result, *, status="completed", operation=None):
    await db.pool.execute(
        """INSERT INTO effect_receipts (execution_key, operation, status, result)
           VALUES ($1, $2, $3, $4::jsonb)""",
        module.source_key(run_id),
        operation or module.OPERATION,
        status,
        json.dumps(result),
    )


async def test_the_run_list_reads_every_runs_sources_at_once(publication_db, monkeypatch):
    f = await fixture(publication_db, monkeypatch, dynamic=True)
    db, run = f.db, await start(f)
    other = await db.create_project(name="Other", state_repo_id="projects/" + uuid4().hex)
    foreign = await _copy_run(db, run, project_id=other.id)
    article = (await db.get_effect(code_article_sources.source_key(f.posts.id))).result
    evidence = (await db.get_effect(code_evidence.source_key(run.id))).result

    # Receipts that say nothing usable, and an article from another project, name no source.
    bare = [await _copy_run(db, run) for _ in range(6)]
    await _receipt(db, code_evidence, bare[0], {"slots": {"posts": {}}})
    await _receipt(db, code_evidence, bare[1], evidence, status="started")
    await _receipt(db, code_evidence, bare[2], evidence, operation="something_else")
    await _receipt(db, code_article_sources, bare[3], {**article, "source_run_id": "no id"})
    await _receipt(db, code_article_sources, bare[4], {**article, "source_run_id": str(foreign)})
    both = await _copy_run(db, run)
    await _receipt(db, code_evidence, both, evidence)
    await _receipt(db, code_article_sources, both, article)

    reads = []

    def counting(name):
        read = getattr(db, name)

        def counted(keys, **kwargs):
            reads.append((name, keys))
            return read(keys, **kwargs)

        monkeypatch.setattr(db, name, counted)

    for name in ("get_effect", "get_effects", "get_runs"):
        counting(name)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app(f)), base_url="https://tin.test"
    ) as client:
        response = await client.get(f"/api/projects/{f.project.id}/runs")
        assert response.status_code == 200, response.text
        listed = {item["id"]: item["selected_sources"] for item in response.json()}
        # However many runs are listed, their receipts and the articles' runs are read once.
        assert [name for name, _ in reads if name != "get_effect"] == ["get_effects", "get_runs"]
        assert not [key for name, key in reads if name == "get_effect" and key.startswith("code-")]
        # And each says what the run's own page says.
        for run_id in (run.id, f.posts.id, both, *bare):
            single = (await client.get(f"/api/workflows/runs/{run_id}")).json()
            assert listed[str(run_id)] == single["selected_sources"]
    assert set(listed[str(run.id)]) == {"posts"}
    assert listed[str(run.id)]["posts"]["run_id"] == str(f.posts.id)
    assert set(listed[str(f.posts.id)]) == {"approved_article"}
    assert listed[str(f.posts.id)]["approved_article"]["run_id"] == str(f.source.id)
    assert set(listed[str(both)]) == {"posts", "approved_article"}
    assert all(listed[str(run_id)] == {} for run_id in bare)
    assert str(foreign) not in listed
