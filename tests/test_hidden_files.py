"""Operators can hide older versions of a project's files from its members. Every reader answers
for a hidden version as it does for a file that isn't there; the Tin team reads them all."""

from __future__ import annotations

import argparse
import inspect
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from disposable_db import migrated_database
from fastapi import FastAPI, HTTPException
from mcp.server.mcpserver.exceptions import ToolError
from test_mcp_agent_ux import a_run, structured
from test_output_resolution import conflict_fixture, request_for
from test_procedure_publication import PATH as OUTPUT_PATH
from test_procedure_publication import publication_db as publication_db

from tin_lite import api, cli
from tin_lite.api import router
from tin_lite.auth import AuthContext, require_user
from tin_lite.code_storage import CodeStorage
from tin_lite.domain import Project
from tin_lite.hidden_files import (
    FileNotAtRevision,
    HiddenFile,
    ReaderStorage,
    missing,
    normalize_pattern,
    parse_before,
    reader_storage,
    shown_run,
)
from tin_lite.leads import Leads
from tin_lite.linkedin_posts import LinkedInPosts
from tin_lite.mcp_server import create_mcp_app
from tin_lite.output_resolution import OutputResolutionError
from tin_lite.people_service import PeopleError
from tin_lite.private_workflows import PrivateWorkflows
from tin_lite.project_files import ProjectFileMutation, ProjectFileService
from tin_lite.workflow_reviews import WorkflowReviews
from tin_lite.x_posts import XPosts

TEAM, MEMBER, OUTSIDER = "user_team", "user_member", "user_outsider"
OLD, NEW = "1" * 40, "2" * 40
MAY, JUNE, JULY = (datetime(2026, month, 1, tzinfo=UTC) for month in (5, 6, 7))
PROJECT = Project(uuid4(), "Example", "projects/example", "main")
TEAM_PROJECT = uuid4()

FILES = {
    OLD: {
        "notes/plan.md": (b"# Plan\n\nfirst wording\n", MAY),
        "drafts/idea.md": (b"# Idea\n\nfirst wording\n", JULY),
        "brand/BRAND.md": (b"# Brand first wording\n", MAY),
        "readme.md": (b"# Readme\n\nfirst wording\n", MAY),
        "undated.md": (b"# Undated first wording\n", None),
    },
    NEW: {
        "notes/plan.md": (b"# Plan\n\nsecond wording\n", JULY),
        "drafts/idea.md": (b"# Idea\n\nfirst wording\n", JULY),
        "brand/BRAND.md": (b"# Brand first wording\n", MAY),
        "readme.md": (b"# Readme\n\nsecond wording\n", JULY),
        "undated.md": (b"# Undated first wording\n", None),
    },
}
# One row of each kind, one whose file has no date, and one on a path a reader looks up itself.
ROWS = [
    HiddenFile("notes/plan.md", JUNE),
    HiddenFile("drafts/"),
    HiddenFile("undated.md", JUNE),
    HiddenFile("brand/*", JUNE),
]
HIDDEN = [
    (OLD, "notes/plan.md"),
    (OLD, "drafts/idea.md"),
    (NEW, "drafts/idea.md"),
    (NEW, "undated.md"),
    (NEW, "brand/BRAND.md"),
]
VISIBLE = [(NEW, "notes/plan.md"), (OLD, "readme.md"), (NEW, "readme.md")]


class Storage:
    """A project at two revisions; `calls` names every storage method that was used."""

    def __init__(self):
        self.calls: list[str] = []
        self.searched = None
        self.history = [(NEW, "Reword", JULY, "modified"), (OLD, "Add", MAY, "added")]

    def _file(self, revision, path):
        return FILES.get(revision, {}).get(path, (None, None))[0]

    async def get_repo(self, repo_id):
        return repo_id

    async def head_sha(self, repo, branch):
        return NEW

    async def list_canonical_files(self, *, repo_id, branch):
        self.calls.append("list_canonical_files")
        return list(FILES[NEW]), NEW

    async def list_canonical_files_at(self, *, repo_id, revision):
        self.calls.append("list_canonical_files_at")
        return list(FILES[revision])

    async def canonical_file_modified_dates(self, *, repo_id, revision):
        self.calls.append("canonical_file_modified_dates")
        return {path: date for path, (_, date) in FILES[revision].items() if date}

    async def search_canonical_files(self, *, repo_id, revision, query, paths=None, limit=50):
        self.searched = paths
        found = [
            {"path": path, "lines": [{"line_number": 1, "text": query}]}
            for path, (content, _) in FILES[revision].items()
            if query.encode() in content
            and (paths is None or any(path == p or path.startswith(f"{p}/") for p in paths))
        ]
        return found[:limit], len(found) > limit

    async def canonical_file_history(self, *, repo_id, branch, path, limit=25):
        return [
            {"revision": sha, "message": message, "author_name": "x", "date": date, "state": state}
            for sha, message, date, state in self.history
            if path in FILES[sha]
        ]

    async def read_canonical_artifact(self, *, repo_id, commit_sha, path):
        self.calls.append("read_canonical_artifact")
        if (content := self._file(commit_sha, path)) is None:
            raise FileNotAtRevision
        return content

    async def read_canonical_artifact_if_exists(self, *, repo_id, commit_sha, path):
        return self._file(commit_sha, path)

    async def read_bounded_project_file(self, *, repo_id, commit_sha, path, max_bytes):
        return self._file(commit_sha, path)

    async def read_output_destination(self, *, repo_id, revision, path):
        content = self._file(revision, path)
        return None if content is None else ("100644", content)

    async def read_project_media(self, *, repo_id, revision, path):
        if (content := self._file(revision, path)) is None:
            raise ValueError("The selected media file is missing.")
        return content

    async def read_workflow_resource(self, *, repo_id, commit_sha, path):
        if (content := self._file(commit_sha, path)) is None:
            raise ValueError("declared workflow resource is missing")
        return content

    async def read_procedure_checkpoint(self, *, repo_id, revision, path, binary=False):
        if (content := self._file(revision, path)) is None:
            raise ValueError("procedure checkpoint has no declared output")
        return content

    async def read_ephemeral_artifact(self, *, repo_id, branch, path):
        return FILES[NEW][path][0]

    async def commit_project_changes(self, *, changes, **values):
        self.calls.append("commit_project_changes")
        return "3" * 40, tuple(change.path for change in changes)

    async def versions_an_undo_restores(self, *, repo_id, branch, commit_sha):
        assert (branch, commit_sha) == ("main", NEW)
        return OLD, self.restores

    async def revert_latest_project_commit(self, **values):
        self.calls.append("revert_latest_project_commit")
        return "4" * 40, self.restores


class Database:
    def __init__(self, rows=ROWS, runs=()):
        self.rows, self.runs = list(rows), {run.id: run for run in runs}
        self.project = PROJECT
        self.pool = SimpleNamespace(fetchval=AsyncMock(return_value=None))
        self.record_mcp_usage = AsyncMock()
        self.record_tin_user = AsyncMock()
        self.list_task_entries = AsyncMock(return_value=[])

    async def has_project_access(self, *, project_id, clerk_user_id, conn=None):
        return (project_id, clerk_user_id) in {
            (PROJECT.id, TEAM),
            (PROJECT.id, MEMBER),
            (TEAM_PROJECT, TEAM),
        }

    async def get_project(self, project_id, conn=None):
        return self.project if project_id == PROJECT.id else None

    async def get_run(self, run_id, conn=None):
        return self.runs.get(run_id)

    async def list_hidden_files(self, project_id):
        assert project_id == PROJECT.id
        return self.rows


SETTINGS = SimpleNamespace(
    work_team_project_id=TEAM_PROJECT,
    switchboard_public_url="https://tin.test",
    clerk_publishable_key="pk_test_test",
    clerk_frontend_api_url="https://clerk.test",
    billing_enabled=False,
)


def member_storage(storage=None, rows=ROWS):
    return ReaderStorage(storage or Storage(), repo_id=PROJECT.state_repo_id, rows=rows)


def http(viewer, database, storage):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[require_user] = lambda: AuthContext(
        clerk_user_id=viewer,
        token_type="session_token",  # noqa: S106
        session_id="sess_test",
    )
    app.state.settings = SETTINGS
    app.state.runtime = SimpleNamespace(database=database, storage=storage)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


def mcp(monkeypatch, viewer, database, storage):
    token = SimpleNamespace(subject=viewer, scopes=["openid"], client_id="client_test")
    monkeypatch.setattr("tin_lite.mcp_server.get_access_token", lambda: token)
    runtime = SimpleNamespace(database=database, storage=storage)
    return create_mcp_app(settings=SETTINGS, auth=SimpleNamespace(), runtime=lambda: runtime)[0]


# The rule itself.


@pytest.mark.parametrize(
    ("pattern", "path", "matches"),
    [
        ("notes/plan.md", "notes/plan.md", True),
        ("notes/plan.md", "notes/plan.md.bak", False),
        ("notes/", "notes/deep/plan.md", True),
        ("notes/", "notes2/plan.md", False),
        ("notes/*.md", "notes/deep/plan.md", True),
        ("notes/*.md", "notes/plan.json", False),
        ("notes/[a].md", "notes/[a].md", True),
    ],
)
def test_a_pattern_is_a_path_a_folder_or_a_glob(pattern, path, matches):
    assert HiddenFile(pattern).matches(path) is matches


@pytest.mark.parametrize("value", ["", " ", "/etc", "a//b", "../x", "a/./b", "a\\b", "a" * 513])
def test_an_operator_cannot_add_a_pattern_that_matches_nothing(value):
    with pytest.raises(ValueError, match="path inside the project"):
        normalize_pattern(value)


def test_before_is_a_utc_date_or_a_time_with_its_offset():
    assert parse_before("2026-06-01") == JUNE
    assert parse_before("2026-06-01T02:00:00+02:00") == JUNE
    for value in ("June", "2026-06-01T00:00:00"):
        with pytest.raises(ValueError, match="with its offset"):
            parse_before(value)


@pytest.mark.asyncio
async def test_both_kinds_of_row_and_a_missing_date():
    storage = member_storage()
    for revision, path in HIDDEN:
        assert await storage.hides(path, revision), (revision, path)
    for revision, path in VISIBLE:
        assert not await storage.hides(path, revision), (revision, path)
    # The day itself is not before it, and the latest date wins when rows overlap.
    assert not await member_storage(rows=[HiddenFile("notes/plan.md", JULY)]).hides(
        "notes/plan.md", NEW
    )
    overlapping = [HiddenFile("notes/", MAY), HiddenFile("notes/plan.md", JUNE)]
    assert await member_storage(rows=overlapping).hides("notes/plan.md", OLD)
    # A name that isn't a commit can't be dated.
    assert await storage.hides("notes/plan.md", "main")


@pytest.mark.asyncio
async def test_only_a_missing_revision_counts_as_no_date():
    storage = Storage()
    storage.canonical_file_modified_dates = AsyncMock(side_effect=FileNotAtRevision)
    assert await member_storage(storage).hides("notes/plan.md", NEW)
    storage.canonical_file_modified_dates = AsyncMock(side_effect=ConnectionError("down"))
    with pytest.raises(ConnectionError):
        await member_storage(storage).hides("notes/plan.md", NEW)


@pytest.mark.asyncio
async def test_a_project_without_rows_and_the_team_read_the_storage_itself():
    storage = Storage()

    async def seen(viewer, rows, settings=SETTINGS):
        return await reader_storage(
            Database(rows), storage, settings, project=PROJECT, clerk_user_id=viewer
        )

    assert await seen(MEMBER, []) is storage
    assert await seen(TEAM, ROWS) is storage
    assert isinstance(await seen(MEMBER, ROWS), ReaderStorage)
    # Without a team project nobody is on the team.
    unset = SimpleNamespace(work_team_project_id=None)
    assert isinstance(await seen(TEAM, ROWS, unset), ReaderStorage)
    assert isinstance(await seen(TEAM, ROWS, None), ReaderStorage)
    assert storage.calls == []


# Every read storage offers.

READS = ("read_", "list_", "search_", "canonical_", "get_", "head_", "find_", "versions_")
# Used by Tin's workers, never for a person; ReaderStorage refuses them.
NOT_FOR_PEOPLE = {
    "get_task_branch_diff",
    "read_ephemeral_artifact_if_exists",
    "versions_an_undo_restores",
}


def test_every_storage_read_is_answered_or_refused():
    reads = {
        name
        for name, _ in inspect.getmembers(CodeStorage, inspect.iscoroutinefunction)
        if name.startswith(READS)
    }
    answered = {name for name in vars(ReaderStorage) if name.startswith(READS)}
    assert reads == answered | NOT_FOR_PEOPLE | (ReaderStorage._UNFILTERED & reads)
    storage = member_storage()
    for name in NOT_FOR_PEOPLE:
        with pytest.raises(AttributeError):
            getattr(storage, name)


async def outcome(call):
    try:
        return await call
    except Exception as exc:  # noqa: BLE001 — the error is the answer compared below
        return type(exc), str(exc), missing(exc)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "revision_name"),
    [
        ("read_canonical_artifact", "commit_sha"),
        ("read_canonical_artifact_if_exists", "commit_sha"),
        ("read_bounded_project_file", "commit_sha"),
        ("read_workflow_resource", "commit_sha"),
        ("read_output_destination", "revision"),
        ("read_project_media", "revision"),
        ("read_procedure_checkpoint", "revision"),
    ],
)
async def test_a_hidden_version_reads_as_a_missing_file(method, revision_name):
    storage = Storage()
    extra = {"max_bytes": 1000} if method == "read_bounded_project_file" else {}

    def read(source, revision, path, repo_id=PROJECT.state_repo_id):
        return outcome(
            getattr(source, method)(
                repo_id=repo_id, path=path, **{revision_name: revision}, **extra
            )
        )

    for revision, path in HIDDEN:
        absent = await read(storage, revision, "absent.md")
        assert await read(member_storage(storage), revision, path) == absent
        # Another repository, such as the workflow registry, isn't the project's files.
        assert await read(member_storage(storage), revision, path, "registry") == await read(
            storage, revision, path
        )
    for revision, path in VISIBLE:
        assert await read(member_storage(storage), revision, path) == await read(
            storage, revision, path
        )


@pytest.mark.asyncio
async def test_a_branch_file_that_any_row_matches_is_missing():
    storage = member_storage()
    values = {"repo_id": PROJECT.state_repo_id, "branch": "run-1"}
    with pytest.raises(LookupError):
        await storage.read_ephemeral_artifact(path="notes/plan.md", **values)
    assert await storage.read_ephemeral_artifact(path="readme.md", **values)


@pytest.mark.asyncio
async def test_search_never_looks_inside_a_hidden_file():
    storage = Storage()
    values = {"repo_id": PROJECT.state_repo_id, "revision": OLD, "query": "first wording"}
    found, more = await member_storage(storage).search_canonical_files(**values, limit=1)
    # Four hidden files match too; neither the count nor has_more may say so.
    assert [item["path"] for item in found] == ["readme.md"] and more is False
    assert storage.searched == ["readme.md"]
    assert await member_storage(storage).search_canonical_files(**values, paths=["notes"]) == (
        [],
        False,
    )


@pytest.mark.asyncio
async def test_a_deletion_is_not_left_as_the_only_trace_of_hidden_versions():
    storage = Storage()
    values = {"repo_id": PROJECT.state_repo_id, "branch": "main", "path": "notes/plan.md"}
    storage.history[0] = (NEW, "Remove", JULY, "deleted")
    assert await member_storage(storage).canonical_file_history(**values) == []
    storage.history[1] = (OLD, "Add", JUNE, "added")
    assert len(await member_storage(storage).canonical_file_history(**values)) == 2


@pytest.mark.asyncio
async def test_a_task_diff_drops_the_files_that_quote_a_hidden_version():
    run = replace(
        a_run(PROJECT.id),
        canonical_commit_sha=NEW,
        task_diff={
            "base_sha": OLD,
            "sha256": "x",
            "files": [
                {"path": "notes/plan.md", "state": "modified", "patch": "-first wording"},
                {"path": "readme.md", "state": "modified", "patch": "+second wording"},
                {"path": "drafts/idea.md", "state": "added", "patch": "+first wording"},
            ],
        },
    )
    shown = await shown_run(member_storage(), run)
    assert [item["path"] for item in shown.task_diff["files"]] == ["readme.md"]
    assert len(run.task_diff["files"]) == 3
    assert await shown_run(Storage(), run) is run


@pytest.mark.asyncio
async def test_a_run_is_shown_without_the_hidden_parts_of_its_diff(monkeypatch):
    run = replace(
        a_run(PROJECT.id),
        canonical_commit_sha=NEW,
        task_diff={
            "base_sha": OLD,
            "files": [{"path": "notes/plan.md", "state": "modified", "patch": "-first wording"}],
        },
    )
    state = SimpleNamespace(
        settings=SETTINGS,
        runtime=SimpleNamespace(database=Database(runs=[run]), storage=Storage()),
    )
    request = SimpleNamespace(app=SimpleNamespace(state=state))
    seen = {
        viewer: await api._run_from_postgres(run.id, request, SimpleNamespace(clerk_user_id=viewer))
        for viewer in (TEAM, MEMBER)
    }
    assert seen[TEAM].task_diff == run.task_diff
    assert seen[MEMBER].task_diff["files"] == []
    with pytest.raises(HTTPException):
        await api._run_from_postgres(run.id, request, SimpleNamespace(clerk_user_id=OUTSIDER))


# The dashboard's API.


def shape(response, *values):
    """An answer without the words that name what was asked for."""
    text = response.text
    for value in values:
        text = text.replace(value, "~")
    return response.status_code, text


@pytest.mark.asyncio
async def test_the_file_api_answers_for_a_hidden_version_as_for_a_missing_file():
    base = f"/api/projects/{PROJECT.id}/files"
    for viewer in (TEAM, MEMBER, OUTSIDER):
        async with http(viewer, Database(), Storage()) as client:
            for revision, path in HIDDEN + VISIBLE:
                for route in ("raw", "document"):
                    params = {"path": path, "revision": revision}
                    answer = await client.get(f"{base}/{route}", params=params)
                    if viewer == OUTSIDER:
                        assert answer.status_code == 404
                        assert "wording" not in answer.text
                    elif viewer == MEMBER and (revision, path) in HIDDEN:
                        absent = await client.get(
                            f"{base}/{route}", params={"path": "absent.md", "revision": revision}
                        )
                        assert absent.status_code == 404
                        assert shape(answer, path) == shape(absent, "absent.md")
                    else:
                        assert answer.status_code == 200, (viewer, revision, path)
                        assert "wording" in answer.text


@pytest.mark.asyncio
async def test_the_file_api_lists_searches_and_dates_only_what_a_member_can_read():
    base = f"/api/projects/{PROJECT.id}/files"
    shown = {
        MEMBER: {OLD: ["readme.md"], NEW: ["notes/plan.md", "readme.md"]},
        TEAM: {revision: sorted(files) for revision, files in FILES.items()},
    }
    for viewer, expected in shown.items():
        async with http(viewer, Database(), Storage()) as client:
            head = await client.get(base)
            assert sorted(f["path"] for f in head.json()["files"]) == expected[NEW]
            for revision, paths in expected.items():
                listing = await client.get(
                    base, params={"revision": revision, "include_modified": "true"}
                )
                assert sorted(f["path"] for f in listing.json()["files"]) == paths
                search = await client.get(
                    f"{base}/search", params={"query": "wording", "revision": revision}
                )
                assert sorted({m["path"] for m in search.json()["matches"]}) == paths
            history = await client.get(f"{base}/history", params={"path": "notes/plan.md"})
            always = await client.get(f"{base}/history", params={"path": "drafts/idea.md"})
        dated = (NEW,) if viewer == MEMBER else (NEW, OLD)
        assert all(sha in history.text for sha in dated)
        assert (OLD in history.text) is (viewer == TEAM)
        assert (NEW in always.text) is (viewer == TEAM)
    async with http(OUTSIDER, Database(), Storage()) as client:
        for answer in (
            await client.get(base),
            await client.get(f"{base}/search", params={"query": "wording"}),
            await client.get(f"{base}/history", params={"path": "readme.md"}),
        ):
            assert answer.status_code == 404


@pytest.mark.asyncio
async def test_run_output_brand_and_memory_over_http():
    hidden = replace(a_run(PROJECT.id), canonical_commit_sha=OLD, artifact_path="notes/plan.md")
    shown = replace(hidden, id=uuid4(), canonical_commit_sha=NEW)
    absent = replace(hidden, id=uuid4(), artifact_path="absent.md")
    seen = {}
    for viewer in (TEAM, MEMBER, OUTSIDER):
        database = Database(runs=[hidden, shown, absent])
        database.project = replace(
            PROJECT,
            memory_index="# Memory first wording",
            memory_index_path="drafts/idea.md",
            memory_commit_sha=NEW,
        )
        async with http(viewer, database, Storage()) as client:
            for run in (hidden, shown, absent):
                for suffix in ("", "/document"):
                    url = f"/api/workflows/runs/{run.id}/artifact{suffix}"
                    seen[viewer, run.id, suffix] = await client.get(url)
            seen[viewer, "brand"] = await client.get(f"/api/projects/{PROJECT.id}/brand")
            seen[viewer, "memory"] = await client.get(f"/api/projects/{PROJECT.id}/memory")
    for suffix in ("", "/document"):
        assert "first wording" in seen[TEAM, hidden.id, suffix].text
        assert "second wording" in seen[MEMBER, shown.id, suffix].text
        assert shape(seen[MEMBER, hidden.id, suffix]) == shape(seen[MEMBER, absent.id, suffix])
        assert seen[MEMBER, hidden.id, suffix].status_code >= 400
        assert seen[OUTSIDER, shown.id, suffix].status_code == 404
    assert seen[TEAM, "brand"].json()["status"] != "missing"
    assert seen[MEMBER, "brand"].json()["status"] == "missing"
    assert seen[TEAM, "memory"].json()["ready"] is True
    memory = seen[MEMBER, "memory"].json()
    assert memory["ready"] is False and memory["content"] is None and memory["path"] is None
    assert seen[OUTSIDER, "brand"].status_code == seen[OUTSIDER, "memory"].status_code == 404


@pytest.mark.asyncio
async def test_a_project_without_rows_makes_no_extra_storage_calls():
    storage = Storage()
    async with http(MEMBER, Database(rows=[]), storage) as client:
        answer = await client.get(
            f"/api/projects/{PROJECT.id}/files/raw",
            params={"path": "drafts/idea.md", "revision": OLD},
        )
    assert answer.status_code == 200
    assert storage.calls == ["list_canonical_files_at", "read_canonical_artifact"]


# MCP.


@pytest.mark.asyncio
async def test_the_mcp_file_tools_answer_for_a_hidden_version_as_for_a_missing_file(monkeypatch):
    pid = str(PROJECT.id)

    async def call(viewer, tool, **arguments):
        server = mcp(monkeypatch, viewer, Database(), Storage())
        return structured(await server.call_tool(tool, {"project_id": pid, **arguments}))

    for revision, path in HIDDEN:
        read = await call(TEAM, "read_project_file", path=path, revision=revision)
        assert "first wording" in read["content"]
        errors = []
        for name in (path, "zzz.qq"):
            with pytest.raises(ToolError) as caught:
                await call(MEMBER, "read_project_file", path=name, revision=revision)
            errors.append(str(caught.value).split(";")[0])
        assert errors[0] == errors[1]
    read = await call(MEMBER, "read_project_file", path="notes/plan.md")
    assert "second wording" in read["content"]

    listed = await call(MEMBER, "list_project_files", revision=OLD)
    assert listed["paths"] == ["readme.md"]
    assert len((await call(TEAM, "list_project_files", revision=OLD))["paths"]) == 5
    found = await call(MEMBER, "search_project_files", query="first wording", revision=OLD)
    assert [m["path"] for m in found["matches"]] == ["readme.md"]
    history = await call(MEMBER, "get_project_file_history", path="notes/plan.md")
    assert [item["revision"] for item in history] == [NEW]
    assert len(await call(TEAM, "get_project_file_history", path="notes/plan.md")) == 2
    assert (await call(MEMBER, "get_brand"))["status"] == "missing"
    assert (await call(TEAM, "get_brand"))["status"] != "missing"
    for tool, arguments in (
        ("read_project_file", {"path": "readme.md"}),
        ("list_project_files", {}),
        ("search_project_files", {"query": "wording"}),
        ("get_project_file_history", {"path": "readme.md"}),
        ("get_brand", {}),
    ):
        with pytest.raises(ToolError, match="not_found"):
            await call(OUTSIDER, tool, **arguments)


@pytest.mark.asyncio
async def test_mcp_run_output_of_a_hidden_version(monkeypatch):
    hidden = replace(a_run(PROJECT.id), canonical_commit_sha=OLD, artifact_path="notes/plan.md")
    absent = replace(hidden, id=uuid4(), artifact_path="absent.md")

    async def read(viewer, run):
        server = mcp(monkeypatch, viewer, Database(runs=[hidden, absent]), Storage())
        return structured(await server.call_tool("read_run_output", {"run_id": str(run.id)}))

    assert "first wording" in (await read(TEAM, hidden))["content"]
    errors = []
    for run in (hidden, absent):
        with pytest.raises(ToolError) as caught:
            await read(MEMBER, run)
        errors.append(str(caught.value))
    assert errors[0] == errors[1] and "not available" in errors[0]
    with pytest.raises(ToolError, match="not_found"):
        await read(OUTSIDER, hidden)


# Services that read files for the person who called them.


def service(kind, viewer_rows=ROWS):
    runtime = SimpleNamespace(database=Database(viewer_rows), storage=Storage())
    return kind(runtime, SETTINGS)


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "method"), [(XPosts, "read"), (LinkedInPosts, "read")])
async def test_a_hidden_draft_is_not_found(kind, method, monkeypatch):
    draft = {"drafts/post.json": (b"{}", JULY)}
    monkeypatch.setitem(FILES, NEW, {**FILES[NEW], **draft})
    for viewer, error in ((MEMBER, LookupError), (OUTSIDER, LookupError)):
        with pytest.raises(error, match="not found"):
            await getattr(service(kind), method)(PROJECT.id, viewer, "drafts/post.json")
    # The team reaches the file itself, whose contents this draft format then refuses.
    with pytest.raises(ValueError):
        await getattr(service(kind), method)(PROJECT.id, TEAM, "drafts/post.json")


@pytest.mark.asyncio
async def test_private_packages_and_lead_files_read_through_the_member():
    for viewer in (MEMBER, TEAM):
        packages = PrivateWorkflows(database=Database(), storage=Storage(), settings=SETTINGS)
        await packages.project(PROJECT.id, viewer)
        read = packages.storage.read_workflow_resource(
            repo_id=PROJECT.state_repo_id, commit_sha=NEW, path="drafts/idea.md"
        )
        leads = Leads(
            Database(),
            await reader_storage(
                Database(), Storage(), SETTINGS, project=PROJECT, clerk_user_id=viewer
            ),
            None,
        )
        if viewer == TEAM:
            assert await read == await leads._file(PROJECT, "drafts/idea.md")
            continue
        with pytest.raises(ValueError, match="missing"):
            await read
        with pytest.raises(PeopleError, match="No file at that path"):
            await leads._file(PROJECT, "drafts/idea.md")


@pytest.mark.asyncio
async def test_comparing_an_article_with_a_hidden_previous_version(monkeypatch):
    previous = replace(a_run(PROJECT.id), canonical_commit_sha=OLD, artifact_path="notes/plan.md")
    revised = replace(
        previous, id=uuid4(), canonical_commit_sha=NEW, review_source_run_id=previous.id
    )
    database = Database(runs=[previous, revised])
    database.pool.fetchrow = AsyncMock(return_value={"artifact_run_id": previous.id})
    database.get_effect = AsyncMock(return_value=None)
    reviews = WorkflowReviews(
        runtime=SimpleNamespace(database=database, storage=Storage()), settings=SETTINGS
    )
    reviews.source = AsyncMock(return_value=(revised, None))
    assert "first wording" in (await reviews.compare(revised.id, TEAM))["previous"]["content"]
    with pytest.raises(LookupError):
        await reviews.compare(revised.id, MEMBER)


@pytest.mark.asyncio
async def test_a_hidden_saved_output_is_neither_compared_nor_applied(publication_db):
    service, storage, run, checkpoint = await conflict_fixture(publication_db)
    member = ReaderStorage(storage, repo_id=storage.repo.id, rows=[HiddenFile(OUTPUT_PATH)])
    assert (await service.compare(run_id=run.id))["saved"]["content"]
    # As when the checkpoint has no output; the API and MCP answer "unavailable" for either.
    with pytest.raises(ValueError, match="no declared output"):
        await service.compare(run_id=run.id, reader=member)
    with pytest.raises((OutputResolutionError, ValueError)):
        await service.resolve(
            run_id=run.id,
            request=request_for(storage, checkpoint),
            actor_clerk_user_id=MEMBER,
            client_id=None,
            reader=member,
        )
    assert storage.repo.writes == 0


# Changes that would bring a hidden version back.


@pytest.mark.asyncio
async def test_a_member_cannot_move_or_undo_a_hidden_version_into_view():
    storage = Storage()
    member = member_storage(storage)
    values = {
        "repo_id": PROJECT.state_repo_id,
        "branch": "main",
        "expected_head_sha": NEW,
        "request_id": "r",
        "message": "m",
    }
    for change in (
        ProjectFileMutation("rename", "drafts/idea.md", new_path="seen.md"),
        ProjectFileMutation("delete", "drafts/idea.md"),
    ):
        with pytest.raises(ValueError, match="project file does not exist: drafts/idea.md"):
            await member.commit_project_changes(changes=(change,), **values)
    storage.restores = ("notes/plan.md",)
    undo = {"repo_id": PROJECT.state_repo_id, "branch": "main", "commit_sha": NEW}
    with pytest.raises(ValueError, match="no restorable parent"):
        await member.revert_latest_project_commit(**undo)
    assert storage.calls.count("commit_project_changes") == 0
    assert "revert_latest_project_commit" not in storage.calls

    await member.commit_project_changes(
        changes=(ProjectFileMutation("rename", "readme.md", new_path="start.md"),), **values
    )
    storage.restores = ("readme.md",)
    await member.revert_latest_project_commit(**undo)
    assert "revert_latest_project_commit" in storage.calls


# Postgres and the operator's command.


@pytest.mark.asyncio
async def test_the_command_adds_lists_changes_and_removes(monkeypatch, capsys):
    async with migrated_database() as db:
        project = await db.create_project(name="Example", state_repo_id="projects/example")
        other = await db.create_project(name="Other", state_repo_id="projects/other")
        monkeypatch.setattr(
            cli,
            "get_settings",
            lambda: SimpleNamespace(runtime_dsn=db._dsn, work_team_project_id=TEAM_PROJECT),
        )

        async def run(action, project_id=project.id, pattern=None, before=None):
            await cli._hidden_files(
                argparse.Namespace(
                    action=action, project_id=project_id, pattern=pattern, before=before
                )
            )
            return capsys.readouterr().out

        assert "hides no files" in await run("list")
        assert "drafts/  always" in await run("add", pattern="drafts/")
        out = await run("add", pattern="notes/plan.md", before="2026-06-01")
        assert "notes/plan.md  versions last changed before 2026-06-01" in out
        await run("add", pattern="notes/plan.md", before="2026-07-01")
        assert await db.list_hidden_files(project.id) == [
            HiddenFile("drafts/"),
            HiddenFile("notes/plan.md", JULY),
        ]
        assert await db.list_hidden_files(other.id) == []
        assert "notes/plan.md" not in await run("remove", pattern="notes/plan.md")
        for problem in (
            run("remove", pattern="notes/plan.md"),
            run("add", project_id=uuid4(), pattern="drafts/"),
            run("add", pattern="../up"),
            run("add", pattern="drafts/", before="soon"),
        ):
            with pytest.raises(SystemExit):
                await problem


@pytest.mark.asyncio
async def test_a_member_commits_and_undoes_through_the_rule():
    async with migrated_database() as db:
        project = await db.create_project(name="Example", state_repo_id=PROJECT.state_repo_id)
        await db.pool.executemany(
            "INSERT INTO project_memberships (project_id, clerk_user_id) VALUES ($1, $2)",
            [(project.id, MEMBER), (project.id, TEAM)],
        )
        await db.hide_files(project.id, "drafts/", None)
        await db.hide_files(project.id, "notes/plan.md", JUNE)
        settings = SimpleNamespace(work_team_project_id=None)
        storage = Storage()
        storage.find_project_change_commit = AsyncMock(return_value=None)
        storage.restores = ("notes/plan.md",)
        files = ProjectFileService(database=db, storage=storage, settings=settings)
        with pytest.raises(ValueError, match="does not exist"):
            await files.commit(
                project=project,
                actor_clerk_user_id=MEMBER,
                client_id=None,
                request_id=uuid4(),
                expected_revision=NEW,
                message="Move",
                changes=[{"operation": "rename", "path": "drafts/idea.md", "new_path": "seen.md"}],
            )
        with pytest.raises(ValueError, match="no restorable parent"):
            await files.revert_latest(
                project=project,
                actor_clerk_user_id=MEMBER,
                client_id=None,
                request_id=uuid4(),
                expected_revision=NEW,
                commit_sha=NEW,
            )
        assert "commit_project_changes" not in storage.calls
        assert "revert_latest_project_commit" not in storage.calls
