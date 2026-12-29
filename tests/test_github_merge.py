"""Merging a pull request Tin opened: only its exact files, only at the head Tin checked."""

import base64
import json
from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest
from test_integrations import PROJECT_ID, USER_ID, FakeIntegrationDatabase, _github_settings

from tin_lite.domain import IntegrationConnection, SideEffectConflictError
from tin_lite.integrations import (
    GITHUB_PROVIDER,
    GitHubFileChange,
    GitHubRepositoryBinding,
    IntegrationAuthorizationError,
    IntegrationService,
)

HEAD = "a" * 40
BASE = "9" * 40
MERGED = "c" * 40
PAGE = "---\ntitle: A page\n---\n\n# A page\n\nThe approved copy.\n"
FILES = (GitHubFileChange(path="content/answers/a-page.md", content=PAGE),)


def connected(database):
    now = datetime.now(UTC)
    connection = IntegrationConnection(
        id=uuid4(),
        project_id=PROJECT_ID,
        provider_key=GITHUB_PROVIDER,
        status="connected",
        external_account_id="42",
        external_account_label="example-org/site",
        configuration={
            "selected_repository": "example-org/site",
            "write_opted_in": True,
            "permissions": {"contents": "write", "pull_requests": "write"},
        },
        credential_ciphertext=None,
        credential_key_version=None,
        connected_by_clerk_user_id=USER_ID,
        last_checked_at=now,
        last_error_code=None,
        created_at=now,
        updated_at=now,
    )
    database.connections[(PROJECT_ID, GITHUB_PROVIDER)] = connection
    return GitHubRepositoryBinding(connection.id, 42, 7, "example-org/site", "main", BASE)


class GitHub:
    """A synthetic GitHub for one pull request; records every request it answers."""

    def __init__(self, *, files=None, merge=None, pull=None):
        self.requests = []
        self.files = (
            files if files is not None else [{"filename": FILES[0].path, "status": "added"}]
        )
        self.merge = merge or httpx.Response(200, json={"sha": MERGED, "merged": True})
        self.pull = pull or {}

    async def __call__(self, request):
        method, path = request.method, request.url.path
        self.requests.append((method, path))
        root = "/repos/example-org/site"
        if method == "POST" and path.endswith("/access_tokens"):
            return httpx.Response(201, json={"token": "installation-token"})
        if method == "GET" and path == root:
            return httpx.Response(
                200,
                json={
                    "id": 7,
                    "full_name": "example-org/site",
                    "default_branch": "main",
                    "allow_merge_commit": True,
                    "allow_squash_merge": True,
                },
            )
        if method == "GET" and path == f"{root}/git/ref/heads/main":
            return httpx.Response(200, json={"object": {"type": "commit", "sha": BASE}})
        if method == "GET" and path == f"{root}/pulls/12":
            return httpx.Response(
                200,
                json={
                    "state": "open",
                    "merged": False,
                    "mergeable": True,
                    "mergeable_state": "clean",
                    "body": "Never leaves the adapter.",
                    "head": {
                        "sha": HEAD,
                        "ref": "tin/0123456789abcdef",
                        "repo": {"full_name": "example-org/site"},
                    },
                    "base": {"ref": "main"},
                    **self.pull,
                },
            )
        if method == "GET" and path == f"{root}/pulls/12/files":
            return httpx.Response(200, json=self.files)
        if method == "GET" and path == f"{root}/contents/{FILES[0].path}":
            assert request.url.params["ref"] == HEAD
            return httpx.Response(200, json={"content": base64.b64encode(PAGE.encode()).decode()})
        if method == "PUT" and path == f"{root}/pulls/12/merge":
            payload = json.loads(request.content)
            assert payload == {
                "sha": HEAD,
                "merge_method": "squash",
                "commit_title": "Add a page (#12)",
            }
            return self.merge
        raise AssertionError(f"unexpected GitHub request {method} {request.url}")


async def merge(service, binding, **overrides):
    values = {
        "project_id": PROJECT_ID,
        "execution_key": "run-3:procedure_pull_request_merge",
        "number": 12,
        "expected_head_sha": HEAD,
        "branch": "tin/0123456789abcdef",
        "files": FILES,
        "expected_binding": binding,
        "commit_title": "Add a page (#12)",
        **overrides,
    }
    return await service.github_merge_pull_request(**values)


def service_for(tmp_path, database, github, client):
    configured, _ = _github_settings(tmp_path)
    return IntegrationService(database=database, settings=configured, client=client)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_merge_state_reports_only_the_verdict_and_head(tmp_path) -> None:
    database = FakeIntegrationDatabase()
    connected(database)
    github = GitHub(pull={"mergeable": None, "mergeable_state": "unknown"})
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        state = await service_for(
            tmp_path, database, github, client
        ).github_pull_request_merge_state(
            project_id=PROJECT_ID, repository="example-org/site", number=12
        )
    assert state == {
        "state": "open",
        "merged": False,
        "merged_at": None,
        "merge_commit_sha": None,
        "url": None,
        "mergeable": None,
        "mergeable_state": "unknown",
        "head_sha": HEAD,
        "head_ref": "tin/0123456789abcdef",
        "base_ref": "main",
        "same_repository": True,
    }


@pytest.mark.asyncio
async def test_merge_checks_the_exact_files_merges_once_and_replays(tmp_path) -> None:
    database = FakeIntegrationDatabase()
    binding = connected(database)
    github = GitHub()
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service = service_for(tmp_path, database, github, client)
        first = await merge(service, binding)
        count = len(github.requests)
        replay = await merge(service, binding)
        with pytest.raises(SideEffectConflictError):
            await merge(
                service,
                binding,
                files=(replace(FILES[0], content="# Another page\n"),),
            )
    assert (
        first
        == replay
        == {
            "merged": True,
            "repository": "example-org/site",
            "number": 12,
            "commit": MERGED,
            "url": f"https://github.com/example-org/site/commit/{MERGED}",
        }
    )
    assert len(github.requests) == count  # A recorded merge makes no GitHub call.
    assert github.requests.count(("PUT", "/repos/example-org/site/pulls/12/merge")) == 1
    receipt = database.call_receipts["run-3:procedure_pull_request_merge"]
    assert receipt.status == "completed" and receipt.capability == "contents.write"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "files",
    [
        [
            {"filename": FILES[0].path, "status": "added"},
            {"filename": "src/app.tsx", "status": "added"},
        ],
        [{"filename": FILES[0].path, "status": "removed"}],
    ],
)
async def test_merge_refuses_a_pull_request_that_changed(tmp_path, files) -> None:
    database = FakeIntegrationDatabase()
    binding = connected(database)
    github = GitHub(files=files)
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        with pytest.raises(IntegrationAuthorizationError, match="changed after Tin opened it"):
            await merge(service_for(tmp_path, database, github, client), binding)
    assert not any(method == "PUT" for method, _ in github.requests)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["added", "modified"])
async def test_merge_requires_the_page_to_be_a_new_file(tmp_path, status) -> None:
    # Rewriting an existing file with the approved copy (a README, another page) is a PR.
    database = FakeIntegrationDatabase()
    binding = connected(database)
    github = GitHub(files=[{"filename": FILES[0].path, "status": status}])
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service = service_for(tmp_path, database, github, client)
        if status == "added":
            assert (await merge(service, binding, new_paths=(FILES[0].path,)))["merged"]
        else:
            with pytest.raises(IntegrationAuthorizationError, match="replace an existing file"):
                await merge(service, binding, new_paths=(FILES[0].path,))
    assert any(method == "PUT" for method, _ in github.requests) is (status == "added")


@pytest.mark.asyncio
async def test_merge_refuses_a_retargeted_pull_request(tmp_path) -> None:
    database = FakeIntegrationDatabase()
    binding = connected(database)
    github = GitHub(pull={"base": {"ref": "release/elsewhere"}})
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        with pytest.raises(IntegrationAuthorizationError, match="destination branch"):
            await merge(service_for(tmp_path, database, github, client), binding)
    assert not any(method == "PUT" for method, _ in github.requests)


@pytest.mark.asyncio
async def test_merge_refused_by_github_is_a_reason_not_an_error(tmp_path) -> None:
    database = FakeIntegrationDatabase()
    binding = connected(database)
    github = GitHub(merge=httpx.Response(405, json={"message": "Base branch was modified"}))
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        result = await merge(service_for(tmp_path, database, github, client), binding)
    assert result == {"merged": False, "reason": "GitHub refused the merge, so Tin left it open."}
    assert database.call_receipts["run-3:procedure_pull_request_merge"].status == "failed"


@pytest.mark.asyncio
async def test_a_lost_merge_response_is_recovered_without_merging_again(tmp_path) -> None:
    database = FakeIntegrationDatabase()
    binding = connected(database)
    github = GitHub(merge=httpx.Response(502, json={"message": "Bad gateway"}))
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service = service_for(tmp_path, database, github, client)
        with pytest.raises(Exception, match="could not complete"):
            await merge(service, binding)
        # GitHub had merged it after all; the retry reads that instead of merging twice.
        github.pull = {"merged": True, "merge_commit_sha": MERGED, "state": "closed"}
        recovered = await merge(service, binding)
    assert recovered["merged"] is True and recovered["commit"] == MERGED
    assert github.requests.count(("PUT", "/repos/example-org/site/pulls/12/merge")) == 1


class Protection(GitHub):
    """GitHub answering the branch's protection summary and its active rules."""

    def __init__(self, branch=None, rules=None):
        super().__init__()
        self.branch, self.rules = branch, rules

    async def __call__(self, request):
        path = request.url.path
        if path == "/repos/example-org/site/branches/main":
            self.requests.append(("GET", path))
            return self.branch or httpx.Response(404, json={"message": "Not Found"})
        if path == "/repos/example-org/site/rules/branches/main":
            self.requests.append(("GET", path))
            return self.rules or httpx.Response(403, json={"message": "Forbidden"})
        return await super().__call__(request)


@pytest.mark.asyncio
async def test_required_checks_come_from_branch_protection_and_rulesets(tmp_path) -> None:
    database = FakeIntegrationDatabase()
    connected(database)
    github = Protection(
        branch=httpx.Response(
            200,
            json={
                "name": "main",
                "protected": True,
                "protection": {
                    "enabled": True,
                    "required_status_checks": {
                        "enforcement_level": "everyone",
                        "contexts": ["build"],
                        "checks": [{"context": "build", "app_id": 1}, {"context": "lint"}],
                    },
                },
            },
        ),
        rules=httpx.Response(
            200,
            json=[
                {"type": "pull_request", "parameters": {}},
                {
                    "type": "required_status_checks",
                    "parameters": {"required_status_checks": [{"context": "e2e"}]},
                },
            ],
        ),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service = service_for(tmp_path, database, github, client)
        found = await service.github_required_status_checks(
            project_id=PROJECT_ID, repository="example-org/site", branch="main"
        )
    assert found == {"readable": True, "contexts": ["build", "lint", "e2e"]}
    # Neither read allowed: nothing says which checks are required.
    github = Protection()
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service = service_for(tmp_path, database, github, client)
        found = await service.github_required_status_checks(
            project_id=PROJECT_ID, repository="example-org/site", branch="main"
        )
    assert found == {"readable": False, "contexts": []}


class Checks(GitHub):
    """GitHub answering one commit's statuses and check runs."""

    def __init__(self, status=None, runs=None):
        super().__init__()
        self.status, self.runs = status, runs

    async def __call__(self, request):
        path = request.url.path
        if path == f"/repos/example-org/site/commits/{HEAD}/status":
            self.requests.append(("GET", path))
            return self.status or httpx.Response(403, json={"message": "Forbidden"})
        if path == f"/repos/example-org/site/commits/{HEAD}/check-runs":
            self.requests.append(("GET", path))
            return self.runs or httpx.Response(403, json={"message": "Forbidden"})
        return await super().__call__(request)


@pytest.mark.asyncio
async def test_commit_checks_list_previews_and_runs_without_their_output(tmp_path) -> None:
    database = FakeIntegrationDatabase()
    connected(database)
    github = Checks(
        status=httpx.Response(
            200,
            json={
                "state": "pending",
                "statuses": [
                    {"context": "Vercel – site", "state": "pending", "description": "Building"},
                    {"context": "netlify/site/deploy-preview", "state": "error"},
                    {"context": "ci/lint", "state": "success"},
                ],
            },
        ),
        runs=httpx.Response(
            200,
            json={
                "total_count": 3,
                "check_runs": [
                    {
                        "name": "build",
                        "status": "completed",
                        "conclusion": "success",
                        "app": {"slug": "github-actions"},
                        "output": {"text": "secret log"},
                    },
                    {
                        "name": "e2e",
                        "status": "in_progress",
                        "conclusion": None,
                        "app": {"slug": "github-actions"},
                    },
                    {
                        "name": "Cloudflare Pages",
                        "status": "completed",
                        "conclusion": "failure",
                        "app": {"slug": "cloudflare-workers-and-pages"},
                    },
                ],
            },
        ),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service = service_for(tmp_path, database, github, client)
        found = await service.github_commit_checks(
            project_id=PROJECT_ID, repository="example-org/site", sha=HEAD
        )
    assert found == {
        "readable": True,
        "checks": [
            {"name": "Vercel – site", "state": "pending", "preview": True},
            {"name": "netlify/site/deploy-preview", "state": "failure", "preview": True},
            {"name": "ci/lint", "state": "success", "preview": False},
            {"name": "build", "state": "success", "preview": False},
            {"name": "e2e", "state": "pending", "preview": False},
            {"name": "Cloudflare Pages", "state": "failure", "preview": True},
        ],
    }
    assert "secret log" not in json.dumps(found)
    # The installation lacks the read-only Checks or Commit statuses permission: never "none".
    github = Checks(status=httpx.Response(200, json={"statuses": []}))
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service = service_for(tmp_path, database, github, client)
        found = await service.github_commit_checks(
            project_id=PROJECT_ID, repository="example-org/site", sha=HEAD
        )
    assert found == {"readable": False, "checks": []}


@pytest.mark.asyncio
async def test_more_checks_than_one_page_are_not_read_as_all_of_them(tmp_path) -> None:
    database = FakeIntegrationDatabase()
    connected(database)
    github = Checks(
        status=httpx.Response(200, json={"total_count": 0, "statuses": []}),
        runs=httpx.Response(
            200,
            json={
                "total_count": 150,
                "check_runs": [
                    {"name": f"job {n}", "status": "completed", "conclusion": "success"}
                    for n in range(100)
                ],
            },
        ),
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service = service_for(tmp_path, database, github, client)
        found = await service.github_commit_checks(
            project_id=PROJECT_ID, repository="example-org/site", sha=HEAD
        )
    assert found == {"readable": False, "checks": [], "truncated": True}


class Rulesets(Protection):
    """GitHub answering what each ruleset lets Tin's app do."""

    def __init__(self, bypasses, *, classic=False, rules=None):
        super().__init__(
            branch=httpx.Response(200, json={"name": "main", "protection": {"enabled": classic}}),
            rules=httpx.Response(
                200,
                json=[
                    {"type": "pull_request", "ruleset_id": 11, "parameters": {}},
                    {
                        "type": "required_status_checks",
                        "ruleset_id": 12,
                        "parameters": {
                            "required_status_checks": [{"context": "build"}, {"context": "api"}]
                        },
                    },
                ]
                if rules is None
                else rules,
            ),
        )
        self.bypasses = bypasses

    async def __call__(self, request):
        prefix = "/repos/example-org/site/rulesets/"
        if request.url.path.startswith(prefix):
            answer = self.bypasses.get(int(request.url.path.removeprefix(prefix)))
            if answer is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json={"current_user_can_bypass": answer})
        return await super().__call__(request)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("github", "allowed"),
    [
        (Rulesets({11: "pull_requests_only", 12: "always"}), True),
        # One ruleset still holds Tin, or can't be read.
        (Rulesets({11: "pull_requests_only", 12: "never"}), False),
        (Rulesets({11: "pull_requests_only"}), False),
        # Classic protection may hold it too, and Tin can't read who bypasses that.
        (Rulesets({11: "always", 12: "always"}, classic=True), False),
        (Rulesets({}, rules=[]), False),
        (Rulesets({11: "always"}, rules=[{"type": "pull_request"}]), False),
        (Protection(), False),
    ],
)
async def test_a_bypass_needs_every_ruleset_on_the_branch(tmp_path, github, allowed) -> None:
    database = FakeIntegrationDatabase()
    connected(database)
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service = service_for(tmp_path, database, github, client)
        found = await service.github_merge_bypass(
            project_id=PROJECT_ID, repository="example-org/site", branch="main"
        )
    assert found == (
        {"allowed": True, "required": ["build", "api"], "rulesets": [11, 12]}
        if allowed
        else {"allowed": False, "required": [], "rulesets": []}
    )


@pytest.mark.asyncio
async def test_a_rule_tin_cannot_check_refuses_the_bypass_by_name(tmp_path) -> None:
    database = FakeIntegrationDatabase()
    connected(database)
    github = Rulesets(
        {11: "always"},
        rules=[
            {"type": "pull_request", "ruleset_id": 11},
            {"type": "code_scanning", "ruleset_id": 11},
        ],
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(github)) as client:
        service = service_for(tmp_path, database, github, client)
        found = await service.github_merge_bypass(
            project_id=PROJECT_ID, repository="example-org/site", branch="main"
        )
    assert found["allowed"] is False and found["unchecked_rule"] == "code_scanning"
