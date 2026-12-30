"""Agent Recs: the tab reads a project's agent-recs/ files, and only for its members."""

from __future__ import annotations

import json
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI

from tin_lite.agent_recs import MANIFEST, files_from_artifact, parse_manifest
from tin_lite.api import router
from tin_lite.auth import AuthContext, require_user

USER = "user_member"
OTHER = "user_stranger"

MANIFEST_BODY = {
    "version": 1,
    "brand": "Acme",
    "pages": [{"id": "search-demand", "name": "Search demand", "state": "doing"}],
}


class FakeStorage:
    def __init__(self, files: dict[str, bytes], revision: str = "rev1") -> None:
        self.files = files
        self.revision = revision
        self.listings = 0

    async def list_canonical_files(self, *, repo_id, branch):
        self.listings += 1
        return list(self.files), self.revision

    async def read_canonical_artifact(self, *, repo_id, commit_sha, path):
        assert commit_sha == self.revision
        return self.files[path]


class FakeDatabase:
    def __init__(self, project_id: UUID) -> None:
        self.project_id = project_id
        self.repo = f"repo-{uuid4()}"  # the listing cache is per repository

    async def list_hidden_files(self, project_id):
        return []

    async def has_project_access(self, *, project_id: UUID, clerk_user_id: str) -> bool:
        return clerk_user_id == USER and project_id == self.project_id

    async def get_project(self, project_id: UUID):
        return SimpleNamespace(id=project_id, state_repo_id=self.repo, canonical_branch="main")


def app_for(database, storage, clerk_user_id: str) -> FastAPI:
    app = FastAPI()
    app.include_router(router)
    app.state.runtime = SimpleNamespace(database=database, storage=storage)
    app.dependency_overrides[require_user] = lambda: AuthContext(
        clerk_user_id=clerk_user_id,
        token_type="session_token",  # noqa: S106
    )
    return app


async def get(project_id: UUID, files: dict[str, bytes], user: str = USER) -> httpx.Response:
    database = FakeDatabase(project_id)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_for(database, FakeStorage(files), user)),
        base_url="http://test",
    ) as client:
        return await client.get(f"/api/projects/{project_id}/agent-recs")


def test_a_manifest_needs_pages_with_ids_and_names() -> None:
    assert parse_manifest(json.dumps(MANIFEST_BODY).encode())["brand"] == "Acme"
    for body, says in [
        (b"[]", "one JSON object"),
        (b"{}", '"pages"'),
        (b'{"pages": []}', '"pages"'),
        (b'{"pages": [{"name": "A"}]}', 'page 1 needs an "id"'),
        (b'{"pages": [{"id": "a"}]}', 'page "a" needs a "name"'),
        (b"\xff", "UTF-8"),
    ]:
        with pytest.raises(ValueError, match=says):
            parse_manifest(body)


async def test_members_get_the_manifest_and_the_json_files_beside_it() -> None:
    project_id = uuid4()
    files = {
        MANIFEST: json.dumps(MANIFEST_BODY).encode(),
        "agent-recs/data.json": b"{}",
        "agent-recs/mentions-to-win/claude.json": b"{}",
        "agent-recs/README.md": b"notes",
        "wiki/INDEX.md": b"",
    }
    response = await get(project_id, files)
    assert response.status_code == 200
    assert response.headers["x-tin-read-source"] == "code.storage"
    body = response.json()
    assert body["revision"] == "rev1"
    assert body["files"] == [
        "agent-recs/data.json",
        "agent-recs/mentions-to-win/claude.json",
        "agent-recs/recs.json",
    ]
    assert body["recs"]["pages"][0]["id"] == "search-demand"
    assert (await get(project_id, files, user=OTHER)).status_code == 404


async def test_a_project_without_agent_recs_has_none() -> None:
    response = await get(uuid4(), {"agent-recs/data.json": b"{}"})
    assert response.status_code == 200
    assert response.json() == {"revision": "rev1", "files": [], "recs": None}


async def test_a_broken_manifest_says_what_is_wrong() -> None:
    response = await get(uuid4(), {MANIFEST: b'{"pages": [}'})
    body = response.json()
    assert response.status_code == 200 and body["recs"] is None
    assert body["problem"].startswith("agent-recs/recs.json isn't valid JSON (line 1")


ARTIFACT = """<!DOCTYPE html><html><head><title>Acme agent recs</title></head><body><script>
const D = {"IVT": [{"name": "Guide"}], "MW_BRAND": "Acme", "MW": {"src": ["runs"],
  "claude": [{"t": "a.com", "pad": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"},
             {"t": "b.com", "pad": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"}],
  "codex": [{"t": "c.com"}]}}, C = {"heads": {}, "ht": {"Effort": "How hard"}};
const STEPS0 = [
  { id: 'technical-setup', name: 'Technical setup', state: 'doing' },
  { id: 'mcp-test', name: 'MCP test', state: 'done', tip: 'It\\'s connected' },
  { id: 'search-demand', name: 'Search demand' },
  { id: 'something-new', name: 'Not rendered' },
];
const latestTip = x => `Against a control on the same ${x.groups}
  ${x.tools ? 'tasks' : 'question groups'} (Dec 10-11)`;
</script></body></html>"""


def test_an_artifact_page_becomes_the_projects_files() -> None:
    files = files_from_artifact(ARTIFACT, part_bytes=80)
    manifest = json.loads(files[MANIFEST])
    assert manifest["brand"] == "Acme"
    assert manifest["pages"] == [
        {"id": "mcp-test", "name": "MCP test", "state": "done", "tip": "It's connected"},
        {"id": "search-demand", "name": "Search demand"},
    ]
    assert manifest["copy"]["ht"] == {"Effort": "How hard"}
    assert manifest["copy"]["heads"]["latest_when"] == "Dec 10-11"
    data = json.loads(files["agent-recs/data.json"])
    assert data["MW"] == {"src": ["runs"]} and data["IVT"] == [{"name": "Guide"}]
    claude = [json.loads(files[f"agent-recs/mentions-to-win/claude-{n}.json"]) for n in (1, 2)]
    assert [part["rows"][0]["t"] for part in claude] == ["a.com", "b.com"]
    assert json.loads(files["agent-recs/mentions-to-win/codex.json"])["rows"] == [{"t": "c.com"}]
    parse_manifest(files[MANIFEST].encode())


def test_an_artifact_without_known_pages_is_refused() -> None:
    with pytest.raises(ValueError, match="none of the pages"):
        files_from_artifact(ARTIFACT.replace("mcp-test", "x").replace("search-demand", "y"))
