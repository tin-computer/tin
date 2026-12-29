"""Where the weekly update's files go: the message and its chart to the client's project, the
working files to the team project, and nothing of the working files on a run a client opens.

Synthetic client and data; every provider and the writer's sandbox are fakes.
"""

from __future__ import annotations

import io
import json
import tarfile
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from intel_fixtures import run
from temporalio.exceptions import ApplicationError
from temporalio.testing import ActivityEnvironment
from test_codex_recovery import pin_api
from test_weekly_update_activities import (
    MONDAY,
    db,  # noqa: F401 (the fixture)
    pack_of,
    setup,
    ts,
    update_document,
    work,
    write_and_publish,
    writer_succeeded,
)

from tin_lite import weekly_update as wu
from tin_lite import weekly_update_files as working
from tin_lite.activities import TinActivities
from tin_lite.auth import AuthContext, require_user
from tin_lite.e2b_runtime import SandboxProcedureResult
from tin_lite.mcp_server import create_mcp_app
from tin_lite.procedures import PinnedCodexProcedure, SandboxProfile

# One phrase per source only the team has, and two of the writer's own.
CALL = "the client said the orchard budget moved"
TASK = "Ask about the lighthouse contract"
LOGGED = "Noted the harbour discount"
SLACK = "the marmalade launch is late"
NARRATION = "Reading what the client said about the orchard"
CLOSING = "Built from the call about the orchard"
TEAM_ONLY = (CALL, TASK, LOGGED, SLACK, NARRATION, CLOSING)
# Everything the workflow may write in a client's project.
CLIENT_FILES = {
    f"reports/weekly-update/{MONDAY}/{name}" for name in ("update.md", "chart.json", "chart.png")
}


async def sources(db, env):  # noqa: F811
    """A call, a task, a log line and a Slack message, each with its phrase."""
    await work(db, env.project.id)
    await db.pool.execute(
        """INSERT INTO work_items (id, project_id, number, title, state, state_changed_at,
               created_at, created_by_clerk_user_id, created_via)
           VALUES ($1, $2, 3, $3, 'doing', $4, $4, 'user_x', 'mcp')""",
        uuid4(),
        env.project.id,
        TASK,
        datetime(2026, 12, 9, tzinfo=UTC),
    )
    await db.pool.execute(
        "INSERT INTO work_log_entries (project_id, day, author, text, via) "
        "VALUES ($1, '2026-12-10', 'Teammate', $2, 'mcp')",
        env.project.id,
        LOGGED,
    )
    if env.team is None:
        return
    env.home.edit(
        {
            f"meetings/{env.slug}/2026-12-09-sync.md": f"# Sync\n\nThen {CALL}.\n".encode(),
            "reports/weekly-update/slack.json": json.dumps(
                {"team": {}, "clients": {env.slug: ["C0CLAW"]}}
            ).encode(),
        },
        message="team files",
    )
    at = ts(datetime(2026, 12, 9, 9, tzinfo=UTC))
    env.slack.messages = {
        "C0CLAW": [[{"ts": at, "user": "U0MAX", "text": SLACK, "replies": []}]],
    }


def written(repo, since: str) -> dict[str, set[bytes]]:
    """Every file each commit after `since` added or changed, on any branch, by path."""
    known = list(repo.commits)
    found: dict[str, set[bytes]] = {}
    for sha in known[known.index(since) + 1 :]:
        before = repo.trees[repo.commits[sha]["parent_shas"][0]]
        for path, entry in repo.trees[sha].items():
            if before.get(path) != entry:
                found.setdefault(path, set()).add(entry[1])
    return found


def assert_no_team_words(text) -> None:
    text = text.decode("utf-8", "replace") if isinstance(text, bytes) else str(text)
    assert not [phrase for phrase in TEAM_ONLY if phrase in text]


def document() -> str:
    """The writer's document: an update fit to post, under notes that quote the sources."""
    return "\n".join(("# Notes", *TEAM_ONLY, "", update_document()))


async def test_nothing_built_from_calls_the_board_or_slack_is_committed_to_the_client(db):  # noqa: F811
    env = await setup(db)
    await sources(db, env)
    start = env.storage.repo.head
    await write_and_publish(db, env, document())
    await env.acts.record_approval(str(env.run_id))
    await env.acts.post(str(env.run_id))
    await env.acts.finish(str(env.run_id))

    # The pack did hold each of them, so the check below checks something.
    pack = await pack_of(db, env)
    assert CALL in pack["meetings.md"].decode() and SLACK in pack["slack.md"].decode()
    assert TASK in pack["work.json"].decode() and LOGGED in pack["work.json"].decode()

    # The client's project: only the update's own files, and none of the team's words.
    files = written(env.storage.repo, start)
    assert set(files) == CLIENT_FILES
    for contents in files.values():
        for content in contents:
            assert_no_team_words(content)

    # The team's: the pack, the writer's document, notes.md and update.json, in one folder.
    kept = env.home.trees[env.home.head]
    ours = {path for path in kept if path.startswith("client-work/")}
    assert env.folder == f"client-work/{env.slug}/weekly-update/{MONDAY}"
    assert all(path.startswith(env.folder + "/") for path in ours)
    assert {f"{env.folder}/notes.md", f"{env.folder}/update.json"} <= ours

    # What a member reads of the run: its row, its Decision, its activity.
    shown = [
        *await db.pool.fetch("SELECT * FROM workflow_runs WHERE project_id = $1", env.project.id),
        *await db.pool.fetch("SELECT * FROM run_decisions WHERE run_id = $1", env.run_id),
        *await db.pool.fetch("SELECT * FROM activity_events WHERE project_id = $1", env.project.id),
    ]
    assert shown
    for row in shown:
        assert_no_team_words(dict(row))
        assert "client-work/" not in str(dict(row))
        assert "notes.md" not in str(dict(row))


@pytest.mark.parametrize(
    "name", ["meetings.md", "slack.md", "work.json", "notes.md", "people.json"]
)
async def test_a_working_file_is_refused_in_a_clients_project(db, name):  # noqa: F811
    """Whatever definition a run is pinned to, the commit itself refuses it."""
    env = await setup(db)
    await env.acts.prepare(str(env.run_id))
    head = env.storage.repo.head
    with pytest.raises(ApplicationError, match="belong in the team project"):
        await env.acts._commit(
            await db.get_run(env.run_id),
            env.project,
            name="pack",
            documents={name: "x"},
            paths={name: f"{wu.folder(MONDAY)}/{name}"},
            limits={name: 100},
        )
    assert env.storage.repo.head == head


async def test_without_a_team_project_the_teams_sources_are_left_out(db):  # noqa: F811
    env = await setup(db, team=None)
    await sources(db, env)
    start = env.storage.repo.head
    await env.acts.prepare(str(env.run_id))
    await env.acts.gather(str(env.run_id))
    pack = await pack_of(db, env)
    assert "metrics.json" in pack and not set(pack) & set(wu.TEAM_SOURCES)
    readme = pack["README.md"].decode()
    for name in ("work", "meetings", "slack"):
        assert f"- {name}: left out: no team project is set" in readme
    assert env.slack.read == []
    for contents in written(env.storage.repo, start).values():
        for content in contents:
            assert_no_team_words(content)


async def test_the_teams_own_update_keeps_its_files_in_its_own_project(db):  # noqa: F811
    env = await setup(db)
    env.acts.settings.work_team_project_id = env.project.id
    await env.acts.prepare(str(env.run_id))
    await env.acts.gather(str(env.run_id))
    kept = (await db.get_effect(f"weekly:{env.run_id}:pack")).result
    assert kept["project_id"] == str(env.project.id)
    folder = f"client-work/tin/weekly-update/{MONDAY}/pack"
    assert kept["paths"]["work.json"] == f"{folder}/work.json"
    assert f"{folder}/work.json" in env.storage.repo.trees[env.storage.repo.head]


async def test_a_run_started_before_the_team_folder_goes_on_with_its_pack(db):  # noqa: F811
    """A receipt from before runs kept a project or a folder: its pack is in the run's own
    project, and what is committed from here on goes to the team's."""
    env = await setup(db)
    await env.acts.prepare(str(env.run_id))
    await db.pool.execute(
        "UPDATE effect_receipts SET result = result - 'files' WHERE execution_key = $1",
        f"weekly:{env.run_id}:prepare",
    )
    assert await working.working_folder(db, env.acts.settings, env.run_id) == {
        "project_id": str(env.team),
        "folder": env.folder,
        "team": True,
    }
    old = {
        name: f"reports/weekly-update/{MONDAY}/pack/{name}"
        for name in ("metrics.json", "people.json")
    }
    await env.acts.gather(str(env.run_id))
    pack = await pack_of(db, env)
    sha = env.storage.repo.edit({path: pack[name] for name, path in old.items()})
    await db.pool.execute(
        "UPDATE effect_receipts SET result = $2::jsonb WHERE execution_key = $1",
        f"weekly:{env.run_id}:pack",
        json.dumps({"canonical_commit_sha": sha, "paths": old}),
    )
    await writer_succeeded(db, env, update_document())
    assert await env.acts.collect(str(env.run_id)) == {"highlights": 5, "unusable": False}
    start = env.storage.repo.head
    await env.acts.publish(str(env.run_id))
    assert set(written(env.storage.repo, start)) == CLIENT_FILES


# The writer's own run.


class Writer:
    """The writer's child run through the real procedure activities, its sandbox a fake that
    reads the week's data and leaves its document at the run's checkpoint."""

    def __init__(self, db, env, monkeypatch):  # noqa: F811
        self.db, self.env, self.inputs, self.sink = db, env, [], None
        writer = self

        async def opened(repo_id):
            return env.storage.at(repo_id)

        path = wu.WRITER_OUTPUT_TEMPLATE

        class Activities(TinActivities):
            async def _pinned_codex_procedure(self, requested_id):
                assert requested_id == writer.run_id
                row = await writer.db.get_workflow(
                    (await writer.db.get_run(requested_id)).workflow_id
                )
                return replace(row, key=wu.WRITER_KEY), PinnedCodexProcedure(
                    workflow_key=wu.WRITER_KEY,
                    prompt="Write it.",
                    entry_skill="weekly-update",
                    skill_files={},
                    output_path=path.format(run_id=writer.run_id),
                    output_media_type="text/markdown",
                    sandbox=SandboxProfile(profile="isolated"),
                )

        self.activities = Activities(
            database=db,
            storage=env.storage,
            sandboxes=SimpleNamespace(
                create=AsyncMock(return_value="writer-sandbox"),
                kill=AsyncMock(),
                is_running=AsyncMock(return_value=False),
            ),
            settings=SimpleNamespace(
                work_team_project_id=env.team,
                switchboard_public_url="https://localhost",
                forward_proxy_url=None,
                app_url="https://app.example",
            ),
        )
        # The team project's repo is there already.
        monkeypatch.setattr(env.storage, "ensure_repo", lambda repo_id, **_: opened(repo_id))
        monkeypatch.setattr(
            env.storage,
            "sandbox_remotes",
            lambda **_: SimpleNamespace(
                canonical_url="https://storage.example/canonical",
                canonical_auth_header="fixture",
                ephemeral_url="https://storage.example/ephemeral",
                ephemeral_auth_header="fixture",
            ),
            raising=False,
        )

        async def compute(*, run, run_input, **_):
            writer.inputs.append(run_input)
            repo = env.storage.repo
            head = repo.head
            revision = repo.edit(
                {run_input.output_path: document().encode()}, parent=run.expected_head_sha
            )
            env.storage.branch_revision, repo.head = revision, head
            return SandboxProcedureResult(revision, CLOSING, CLOSING)

        monkeypatch.setattr(self.activities, "_run_accounted_procedure", compute)

    async def start(self):
        self.run_id = await run(
            self.db,
            self.env.project.id,
            wu.WRITER_KEY + "_judge",
            status="pending",
            inputs={"parent_run_id": str(self.env.run_id), "week_start": MONDAY.isoformat()},
        )
        await pin_api(self.db, await self.db.get_run(self.run_id))
        await self.db.attach_sandbox(
            run_id=self.run_id,
            sandbox_id="writer-sandbox",
            lease_owner="writer",
            expected_head_sha=self.env.storage.repo.head,
            ephemeral_branch=f"procedures/{self.run_id}/1",
            require_active=True,
        )
        await self.do("persist_codex_procedure_artifact")

    async def do(self, name):
        return await ActivityEnvironment().run(getattr(self.activities, name), str(self.run_id))

    async def finish(self):
        await self.do("commit_codex_procedure_artifact")
        assert await self.do("request_codex_procedure_review") is False
        await self.do("project_codex_procedure_result")


@pytest.fixture
async def writer(db, monkeypatch):  # noqa: F811
    env = await setup(db)
    await sources(db, env)
    await env.acts.prepare(str(env.run_id))
    await env.acts.gather(str(env.run_id))
    writer = Writer(db, env, monkeypatch)
    writer.start_head = env.storage.repo.head
    await writer.start()
    return writer


async def test_the_writer_gets_the_pack_as_a_folder_in_its_sandbox(db, writer):  # noqa: F811
    [run_input] = writer.inputs
    [(name, archive)] = run_input.workspace_references
    assert name == working.PACK_REFERENCE
    with tarfile.open(fileobj=io.BytesIO(archive)) as unpacked:
        files = {m.name: unpacked.extractfile(m).read() for m in unpacked.getmembers()}
    assert files == await pack_of(db, writer.env)
    prompt = run_input.context["prompt"]
    assert "/home/user/repos/_tin/weekly-update/" in prompt
    # An update saved on an earlier version still names the old folder; the brief corrects it.
    assert f"reports/weekly-update/{MONDAY}/pack/" in prompt
    # The brief says where the pack is, never what is in it, and keeps no narration.
    assert_no_team_words(json.dumps(run_input.context))
    assert run_input.progress_sink is None and run_input.interrupted_output_sink is None


async def test_the_writers_document_is_the_teams_and_its_run_shows_none_of_it(
    db,  # noqa: F811
    writer,
    monkeypatch,
):
    env, run_id = writer.env, writer.run_id
    # Saved but not yet published: nothing is offered as a saved output.
    waiting = await db.get_run(run_id)
    assert waiting.retained_output is None and waiting.canonical_commit_sha is None
    await writer.finish()
    writes = env.home.writes
    await writer.finish()  # a retry writes nothing again
    assert env.home.writes == writes

    path = f"{env.folder}/writer-{run_id}.md"
    assert env.home.trees[env.home.head][path][1].decode() == document()
    # The client's branch never moved.
    assert env.storage.repo.head == writer.start_head
    done = await db.get_run(run_id)
    assert done.status.value == "succeeded" and not done.lease_active
    assert (done.artifact_path, done.canonical_commit_sha, done.retained_output) == (None,) * 3
    ready = await db.pool.fetchval(
        "SELECT summary FROM activity_events "
        "WHERE run_id = $1 AND event_type = 'codex_procedure_ready'",
        run_id,
    )
    assert ready == working.WRITER_SUMMARY
    rows = [
        await db.pool.fetchrow("SELECT * FROM workflow_runs WHERE id = $1", run_id),
        *await db.pool.fetch("SELECT * FROM activity_events WHERE run_id = $1", run_id),
    ]
    checkpoint = env.storage.branch_revision
    for row in rows:
        assert_no_team_words(dict(row))
        assert "client-work/" not in str(dict(row)) and checkpoint not in str(dict(row))

    # The parent reads it from there.
    project = await db.get_project(env.project.id)
    assert (await working.writer_document(db, env.storage, done, project)).decode() == document()

    await no_member_reads(db, env, run_id, monkeypatch)


async def no_member_reads(db, env, run_id, monkeypatch):  # noqa: F811
    """A member of the client's project asks for the writer's output every way there is."""
    from tin_lite.api import router

    await db.record_tin_user("user_member")
    await db.grant_project_membership(project_id=env.project.id, clerk_user_id="user_member")
    runtime = SimpleNamespace(database=db, storage=env.storage)
    app = FastAPI()
    app.include_router(router)
    app.state.runtime = runtime
    app.dependency_overrides[require_user] = lambda: AuthContext(
        clerk_user_id="user_member",
        token_type="session_token",  # noqa: S106
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        for end in ("", "/document"):
            for query in ("", "?source=retained"):
                got = await client.get(f"/api/workflows/runs/{run_id}/artifact{end}{query}")
                assert got.status_code in (404, 409), (end, query, got.status_code)
                assert_no_team_words(got.content)

    token = SimpleNamespace(subject="user_member", scopes=["openid"], client_id="test_client")
    monkeypatch.setattr("tin_lite.mcp_server.get_access_token", lambda: token)
    server, _ = create_mcp_app(
        settings=SimpleNamespace(
            switchboard_public_url="https://tin.test",
            clerk_frontend_api_url="https://clerk.tin.test",
        ),
        auth=SimpleNamespace(),
        runtime=lambda: runtime,
    )
    from mcp.server.mcpserver.exceptions import ToolError

    for source in ("canonical", "retained"):
        with pytest.raises(ToolError):
            await server.call_tool("read_run_output", {"run_id": str(run_id), "source": source})


async def test_any_other_procedure_keeps_its_result_in_its_own_project(db):  # noqa: F811
    env = await setup(db)
    other = SimpleNamespace(input={})
    assert await working.team_folder_for(db, env.acts.settings, other, "content.plan") is None
