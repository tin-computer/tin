"""What an agent reads from Tin's MCP: answers that fit, errors that say what to do next, and
a way to ask what Tin did."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from tin_lite.domain import RunStatus, WorkflowRun
from tin_lite.mcp_server import (
    ANSWER_BUDGET,
    _cost_view,
    _run_times,
    _since,
    create_mcp_app,
)

MEMBER = "user_member"
NOW = datetime(2026, 12, 9, 12, tzinfo=UTC)


def a_run(project_id, **values) -> WorkflowRun:
    run_id = uuid4()
    run = WorkflowRun(
        id=run_id,
        project_id=project_id,
        workflow_id=uuid4(),
        executor="research.deep_dive",
        definition_commit_sha="a" * 40,
        temporal_workflow_id=f"run-{run_id}",
        thread_id=str(run_id),
        generation=1,
        fencing_token=1,
        status=RunStatus.SUCCEEDED,
        created_at=NOW - timedelta(hours=2),
        started_at=NOW - timedelta(hours=2),
        finished_at=NOW - timedelta(hours=1),
    )
    return replace(run, **values)


def harness(monkeypatch, *, projects=(), runs=(), costs=None, files=None):
    project = projects[0] if projects else SimpleNamespace(id=uuid4(), name="Acme")
    projects = list(projects) or [project]
    by_id = {p.id: p for p in projects}
    for item in projects:
        item.state_repo_id = getattr(item, "state_repo_id", "repo")
        item.canonical_branch = "main"
    run_map = {run.id: run for run in runs}
    files = files or {}
    db = SimpleNamespace(
        has_project_access=AsyncMock(return_value=True),
        list_hidden_files=AsyncMock(return_value=[]),
        record_mcp_usage=AsyncMock(),
        record_tin_user=AsyncMock(),
        get_project=AsyncMock(side_effect=lambda pid: by_id.get(pid)),
        get_run=AsyncMock(side_effect=lambda rid: run_map.get(rid)),
        list_projects_for_user=AsyncMock(return_value=projects),
        list_recent_runs=AsyncMock(
            return_value=[(run, "research.deep_dive", "Research") for run in runs]
        ),
        list_runs=AsyncMock(return_value=list(runs)),
        run_costs=AsyncMock(return_value=costs or {}),
    )
    storage = SimpleNamespace(
        list_canonical_files=AsyncMock(return_value=(list(files), "b" * 40)),
        list_canonical_files_at=AsyncMock(return_value=list(files)),
        read_canonical_artifact=AsyncMock(side_effect=lambda **kw: files[kw["path"]].encode()),
    )
    runtime = SimpleNamespace(database=db, storage=storage)
    token = SimpleNamespace(subject=MEMBER, scopes=["openid"], client_id="client_test")
    monkeypatch.setattr("tin_lite.mcp_server.get_access_token", lambda: token)
    server, _ = create_mcp_app(
        settings=SimpleNamespace(
            switchboard_public_url="https://tin.test",
            clerk_frontend_api_url="https://clerk.test",
            billing_enabled=False,
        ),
        auth=SimpleNamespace(),
        runtime=lambda: runtime,
    )
    return SimpleNamespace(server=server, project=project, db=db, storage=storage)


def structured(result):
    return result.structured_content.get("result", result.structured_content)


async def failure(server, tool: str, arguments: dict) -> str:
    with pytest.raises(ToolError) as caught:
        await server.call_tool(tool, arguments)
    return str(caught.value)


def test_since_takes_a_date_or_a_time_and_names_a_bad_one():
    assert _since("2026-12-01") == datetime(2026, 12, 1, tzinfo=UTC)
    assert _since("2026-12-01T10:00:00Z") == datetime(2026, 12, 1, 10, tzinfo=UTC)
    assert _since(None) is None and _since("  ") is None
    with pytest.raises(ValueError, match="since must be a date"):
        _since("last week")


def test_run_times_and_costs_say_only_what_is_known():
    run = a_run(uuid4(), finished_at=None)
    assert set(_run_times(run)) == {"created_at", "started_at"}
    assert _cost_view(None) == {}
    settled = {"status": "settled", "charged_nanos": 1_230_000_000, "used_nanos": 0}
    assert _cost_view({**settled, "in_parent": False}) == {"charged_usd": "1.23"}
    running = {"status": "reserved", "charged_nanos": None, "used_nanos": 40_000_000}
    assert _cost_view({**running, "in_parent": False}) == {"cost_so_far_usd": "0.04"}
    assert "included" in _cost_view({**running, "in_parent": True})["cost"]


def test_authoring_guide_index_fits_and_each_file_is_one_call_away():
    from tin_lite import private_workflows as pw

    guide = pw.authoring_guide(settings=SimpleNamespace(), project_id=uuid4())
    index = pw.authoring_guide_part(guide)
    assert len(json.dumps(index)) < ANSWER_BUDGET
    assert not any(section in index for section in pw.GUIDE_FILE_SECTIONS)
    listed = [item["path"] for section in index["files"].values() for item in section]
    assert listed and all(
        len(json.dumps(pw.authoring_guide_part(guide, path))) < ANSWER_BUDGET for path in listed
    )
    one = pw.authoring_guide_part(guide, listed[0])
    assert one["content"] and one["path"] == listed[0]
    with pytest.raises(LookupError, match="not one of the guide's example files"):
        pw.authoring_guide_part(guide, "nope.md")


async def test_activity_answers_what_tin_did_across_projects(monkeypatch):
    acme = SimpleNamespace(id=uuid4(), name="Acme")
    quiet = SimpleNamespace(id=uuid4(), name="Quiet Co")
    done = a_run(acme.id, artifact_path="reports/digest.md")
    waiting = a_run(acme.id, status=RunStatus.NEEDS_INPUT, finished_at=None)
    costs = {done.id: {"status": "settled", "charged_nanos": 500_000_000, "in_parent": False}}
    h = harness(monkeypatch, projects=[acme, quiet], runs=[done, waiting], costs=costs)
    activity = structured(await h.server.call_tool("list_activity", {"since": "2026-12-01"}))
    assert activity["since"].startswith("2026-12-01")
    assert h.db.list_recent_runs.await_args.kwargs["since"] == datetime(2026, 12, 1, tzinfo=UTC)
    (project,) = activity["projects"]
    assert project["project"] == "Acme" and project["waiting"] == [str(waiting.id)]
    assert project["counts"] == {"done": 1, "waiting for you": 1}
    first = next(run for run in project["runs"] if run["run_id"] == str(done.id))
    assert first["charged_usd"] == "0.50" and first["finished_at"]
    assert first["artifact_path"] == "reports/digest.md"
    assert activity["quiet_projects"] == ["Quiet Co"]


async def test_activity_reads_past_teammates_runs_and_pages_older(monkeypatch):
    """Dropping a teammate's personal runs after the query must not hide older runs."""
    acme = SimpleNamespace(id=uuid4(), name="Acme")
    mine = [a_run(acme.id, created_at=NOW - timedelta(hours=i)) for i in range(1, 6)]
    theirs = [
        a_run(
            acme.id,
            executor="social.linkedin_feed",
            started_by_clerk_user_id="user_teammate",
            created_at=NOW - timedelta(minutes=30 + i),
        )
        for i in range(3)
    ]
    ordered = sorted(theirs + mine, key=lambda run: run.created_at, reverse=True)
    h = harness(monkeypatch, projects=[acme])

    async def recent(*, project_ids, since, limit, before=None):
        rows = [r for r in ordered if before is None or (r.created_at, r.id) < before]
        return [(r, "research.deep_dive", "Research") for r in rows[:limit]]

    h.db.list_recent_runs.side_effect = recent
    monkeypatch.setattr(
        "tin_lite.mcp_server._teammates",
        lambda executor, starter, viewer: starter == "user_teammate",
    )
    page = structured(await h.server.call_tool("list_activity", {"limit": 3}))
    shown = [run["run_id"] for run in page["projects"][0]["runs"]]
    assert shown == [str(run.id) for run in mine[:3]] and page["truncated"] is True
    rest = structured(
        await h.server.call_tool("list_activity", {"limit": 3, "before": page["next"]})
    )
    assert [run["run_id"] for run in rest["projects"][0]["runs"]] == [
        str(run.id) for run in mine[3:]
    ]
    assert "truncated" not in rest and "next" not in rest
    assert "before must be" in await failure(h.server, "list_activity", {"before": "x|y"})


async def test_project_runs_carry_times_cost_and_since(monkeypatch):
    run = a_run(uuid4())
    h = harness(monkeypatch, runs=[run])
    h.project.id = run.project_id
    h.db.get_project.side_effect = lambda pid: h.project
    rows = structured(
        await h.server.call_tool(
            "list_project_runs", {"project_id": str(run.project_id), "since": "2026-12-08"}
        )
    )
    assert rows[0]["created_at"] and rows[0]["finished_at"] and rows[0]["status_label"] == "done"
    assert h.db.list_runs.await_args.kwargs["since"] == datetime(2026, 12, 8, tzinfo=UTC)


async def test_output_of_an_unfinished_run_is_not_ready(monkeypatch):
    run = a_run(uuid4(), status=RunStatus.RUNNING, finished_at=None)
    h = harness(monkeypatch, runs=[run])
    h.db.get_project.side_effect = lambda pid: h.project
    text = await failure(h.server, "read_run_output", {"run_id": str(run.id)})
    assert "not_ready: the run is working" in text and "get_run" in text


async def test_project_files_read_at_the_current_revision_in_parts(monkeypatch):
    long = "x" * 70_000
    h = harness(monkeypatch, files={"company.md": long, "log.md": "short"})
    pid = str(h.project.id)
    whole = structured(
        await h.server.call_tool("read_project_file", {"project_id": pid, "path": "log.md"})
    )
    assert whole == {"path": "log.md", "revision": "b" * 40, "content": "short"}
    first = structured(
        await h.server.call_tool("read_project_file", {"project_id": pid, "path": "company.md"})
    )
    assert first["truncated"] and first["next"] == 60_000 and len(first["content"]) == 60_000
    rest = structured(
        await h.server.call_tool(
            "read_project_file", {"project_id": pid, "path": "company.md", "offset": 60_000}
        )
    )
    assert len(rest["content"]) == 10_000 and "next" not in rest
    text = await failure(h.server, "read_project_file", {"project_id": pid, "path": "compny.md"})
    assert "not_found" in text and "did you mean company.md" in text


async def test_request_ids_are_uuids_in_the_schema(monkeypatch):
    h = harness(monkeypatch)
    tools = {tool.name: tool for tool in await h.server.list_tools()}
    schema = tools["commit_project_changes"].input_schema["properties"]["request_id"]
    assert schema["format"] == "uuid" and "fresh UUID" in schema["description"]


async def test_recent_runs_and_costs_read_from_postgres():
    from disposable_db import migrated_database

    async with migrated_database(max_size=4) as db:
        acme = await db.create_project(name="Acme", state_repo_id="projects/acme")
        other = await db.create_project(name="Other", state_repo_id="projects/other")
        workflow_id = uuid4()
        await db.pool.execute(
            """INSERT INTO workflows (id, key, title, executor, definition_repo_id,
                   definition_path, current_commit_sha, version_label, definition)
               VALUES ($1, 'research.deep_dive', 'Research', 'codex.procedure',
                       'registry/workflows', 'research.json', $2, '1', '{}')""",
            workflow_id,
            "a" * 40,
        )
        old, _ = await db.create_run(project_id=acme.id, workflow_id=workflow_id)
        new, _ = await db.create_run(project_id=acme.id, workflow_id=workflow_id)
        elsewhere, _ = await db.create_run(project_id=other.id, workflow_id=workflow_id)
        await db.pool.execute(
            "UPDATE workflow_runs SET created_at = now() - interval '10 days' WHERE id = $1",
            old.id,
        )
        week_ago = datetime.now(UTC) - timedelta(days=7)
        recent = await db.list_runs(project_id=acme.id, since=week_ago)
        assert [run.id for run in recent] == [new.id]
        assert len(await db.list_runs(project_id=acme.id)) == 2
        rows = await db.list_recent_runs(project_ids=[acme.id, other.id], since=week_ago)
        assert {run.id for run, _, _ in rows} == {new.id, elsewhere.id}
        assert all(key == "research.deep_dive" for _, key, _ in rows)
        first, *_ = rows
        older = await db.list_recent_runs(
            project_ids=[acme.id, other.id],
            since=week_ago,
            before=(first[0].created_at, first[0].id),
        )
        assert {run.id for run, _, _ in older} == {new.id, elsewhere.id} - {first[0].id}
        assert await db.run_costs([new.id]) == {}
        assert await db.run_costs([]) == {}


def test_work_details_are_cut_unless_asked_for_in_full():
    from tin_lite.work_mcp import DETAIL_CUT, _compact

    item = {"title": "t", "detail": "d" * 3000, "assignee": None, "stale": False}
    cut = _compact(item, full=False)
    assert len(cut["detail"]) <= DETAIL_CUT + 2 and cut["detail_cut"] is True
    assert "stale" not in cut and cut["assignee"] is None
    assert _compact(item)["detail"] == "d" * 3000 and "detail_cut" not in _compact(item)


def test_big_steps_show_twenty_circles_with_counts_and_page_by_name() -> None:
    import pytest
    from mcp.server.mcpserver.exceptions import ToolError

    from tin_lite.work_mcp import STEP_ITEMS, shape_streams

    people = [
        {"key": f"s:plan:p{i}:{stage}", "text": f"P{i}: {stage}", "status": "none", "tip": "t"}
        for i in range(300)
        for stage in ("messaged", "replied", "meeting")
    ]
    people[0]["status"] = "green"
    streams = [
        {
            "stream": "warm-outreach",
            "name": "Warm outreach",
            "steps": [
                {"key": "setup", "title": "Setup", "items": people[:3]},
                {"key": "outreach-plan", "title": "Outreach plan", "items": people},
            ],
        }
    ]

    overview = shape_streams(streams)
    small, big = overview[0]["steps"]
    assert "items_cut" not in small and len(small["items"]) == 3
    assert len(big["items"]) == STEP_ITEMS and big["items_total"] == 900
    assert big["item_counts"] == {"green": 1, "none": 899} and big["items_cut"] is True
    assert all("tip" not in item for item in big["items"])

    page = shape_streams(streams, step="outreach-plan", keep_tips=True, offset=850, limit=40)
    (only,) = page[0]["steps"]
    assert len(only["items"]) == 40 and only["next"] == 890 and only["items"][0]["tip"] == "t"
    last = shape_streams(streams, step="Outreach plan", offset=890, limit=40)
    assert len(last[0]["steps"][0]["items"]) == 10 and "next" not in last[0]["steps"][0]

    with pytest.raises(ToolError, match="not_found: no step 'plan' here; steps: setup"):
        shape_streams(streams, step="plan")
