"""Older versions of a project's files that its members can't read, but the Tin team can.

An operator marks paths with `tin-lite hidden-files`. A row without `before` hides matching
files at every version; a row with a date hides the versions last changed before it. Whoever
reads project files for a member asks `reader_storage` for the project's storage and reads
through that: in a project with rows, it answers for a hidden version exactly as it would for a
file that isn't there. The Tin team, and any project without rows, gets the storage itself, so
nothing more is read for them.

Only the project's own repository is filtered: a run's pinned workflow definition can live in
another. Every read `CodeStorage` offers is either answered here or not offered at all, so a
new one stays unavailable to members of these projects until it is added.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from typing import Any

import httpx

MAX_PATTERN = 512
_SHA = re.compile(r"[0-9a-f]{40}\Z")


@dataclass(frozen=True)
class HiddenFile:
    """One row: which paths, and the time their version must have changed since to be read."""

    path_pattern: str
    before: datetime | None = None

    def matches(self, path: str) -> bool:
        pattern = self.path_pattern
        return path == pattern or fnmatchcase(
            path, f"{pattern}*" if pattern.endswith("/") else pattern
        )


class FileNotAtRevision(LookupError, httpx.HTTPStatusError):
    """A hidden version, raised as storage raises a missing file: callers that look for its
    404 and callers that look for a LookupError both see a file that isn't there."""

    def __init__(self) -> None:
        request = httpx.Request("GET", "https://code.storage/file")
        httpx.HTTPStatusError.__init__(
            self,
            "project file not found at this revision",
            request=request,
            response=httpx.Response(404, request=request),
        )


def normalize_pattern(value: str) -> str:
    """A pattern an operator typed, or ValueError when it could never match a project path."""
    pattern = value.strip()
    parts = pattern.removesuffix("/").split("/")
    if (
        not pattern
        or len(pattern) > MAX_PATTERN
        or "\\" in pattern
        or any(part in {"", ".", ".."} for part in parts)
    ):
        raise ValueError(
            "give a path inside the project, such as notes/plan.md, notes/ or notes/*.md"
        )
    return pattern


def parse_before(value: str) -> datetime:
    """An operator's date (midnight UTC) or a time with its offset."""
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        parsed = None
    if parsed is not None and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        return parsed.replace(tzinfo=UTC)
    if parsed is None or parsed.tzinfo is None:
        raise ValueError(
            "give a date such as 2026-05-01, or a time with its offset such as "
            "2026-05-01T09:30:00+00:00"
        )
    return parsed.astimezone(UTC)


async def on_team(database: Any, settings: Any, clerk_user_id: str) -> bool:
    """The Work tools' rule: a member of the Tin team's own project."""
    team = getattr(settings, "work_team_project_id", None)
    return team is not None and await database.has_project_access(
        project_id=team, clerk_user_id=clerk_user_id
    )


async def reader_storage(
    database: Any, storage: Any, settings: Any, *, project: Any, clerk_user_id: str
) -> Any:
    """The project's storage as this person may read it. Authorize the project first."""
    if storage is None or isinstance(storage, ReaderStorage):
        return storage
    rows = await database.list_hidden_files(project.id)
    if not rows or await on_team(database, settings, clerk_user_id):
        return storage
    return ReaderStorage(storage, repo_id=project.state_repo_id, rows=rows)


async def project_reader(runtime: Any, settings: Any, project_id: Any, clerk_user_id: str) -> Any:
    """`reader_storage` for a service that holds a project's id. Authorize the project first."""
    storage = getattr(runtime, "storage", None)
    project = await runtime.database.get_project(project_id)
    if project is None:
        raise LookupError("project not found")
    return await reader_storage(
        runtime.database, storage, settings, project=project, clerk_user_id=clerk_user_id
    )


class ReaderStorage:
    """CodeStorage's reads for one member of one project that has hidden files."""

    # Neither returns a file's contents or its history.
    _UNFILTERED = frozenset({"get_repo", "head_sha", "procedure_checkpoint_revision"})

    def __init__(self, storage: Any, *, repo_id: str, rows: Iterable[HiddenFile]) -> None:
        self._storage = storage
        self._repo_id = repo_id
        self._rows = tuple(rows)
        self._dates: dict[str, dict[str, datetime]] = {}

    def __getattr__(self, name: str) -> Any:
        if name in self._UNFILTERED:
            return getattr(self._storage, name)
        raise AttributeError(f"{name} is not available to a member of a project with hidden files")

    async def hidden(self, paths: Iterable[str], revision: str | None) -> set[str]:
        """Which of these paths this person can't read at the revision."""
        found: set[str] = set()
        dated: dict[str, datetime] = {}
        for path in paths:
            rows = [row for row in self._rows if row.matches(path)]
            if any(row.before is None for row in rows):
                found.add(path)
            elif rows:
                dated[path] = max(row.before for row in rows if row.before is not None)
        if dated:
            changed = await self._modified(revision)
            found |= {
                path
                for path, before in dated.items()
                if (date := changed.get(path)) is None or date < before
            }
        return found

    async def hides(self, path: str, revision: str | None) -> bool:
        return bool(await self.hidden([path], revision))

    async def _modified(self, revision: str | None) -> dict[str, datetime]:
        """Each file's last change at the revision; none when they can't be told, which hides."""
        if not isinstance(revision, str) or not _SHA.fullmatch(revision):
            return {}
        if revision not in self._dates:
            try:
                self._dates[revision] = await self._storage.canonical_file_modified_dates(
                    repo_id=self._repo_id, revision=revision
                )
            except Exception as exc:
                if not missing(exc):
                    raise
                self._dates[revision] = {}
        return self._dates[revision]

    async def _hides(self, repo_id: str, path: str, revision: str | None) -> bool:
        return repo_id == self._repo_id and await self.hides(path, revision)

    # Listings, search and history.

    async def list_canonical_files(self, *, repo_id: str, branch: str) -> tuple[list[str], str]:
        paths, revision = await self._storage.list_canonical_files(repo_id=repo_id, branch=branch)
        return await self._shown(repo_id, paths, revision), revision

    async def list_canonical_files_at(self, *, repo_id: str, revision: str) -> list[str]:
        paths = await self._storage.list_canonical_files_at(repo_id=repo_id, revision=revision)
        return await self._shown(repo_id, paths, revision)

    async def _shown(self, repo_id: str, paths: list[str], revision: str) -> list[str]:
        if repo_id != self._repo_id:
            return paths
        hidden = await self.hidden(paths, revision)
        return [path for path in paths if path not in hidden]

    async def canonical_file_modified_dates(
        self, *, repo_id: str, revision: str
    ) -> dict[str, datetime]:
        dates = await self._storage.canonical_file_modified_dates(
            repo_id=repo_id, revision=revision
        )
        shown = set(await self._shown(repo_id, list(dates), revision))
        return {path: date for path, date in dates.items() if path in shown}

    async def search_canonical_files(
        self,
        *,
        repo_id: str,
        revision: str,
        query: str,
        paths: list[str] | None = None,
        limit: int = 50,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Search only what this person can read. Leaving hidden matches out of the answer isn't
        enough: how many came back, and has_more, would still tell what a hidden file says."""
        search = self._storage.search_canonical_files
        scope = paths
        if repo_id == self._repo_id:
            present = await self._storage.list_canonical_files_at(
                repo_id=repo_id, revision=revision
            )
            hidden = await self.hidden(present, revision)
            if hidden:
                wanted = {path for path in present if path not in hidden and _in_scope(path, paths)}
                if not wanted:
                    return [], False
                scope = _covering(wanted, present)
                matches, more = await search(
                    repo_id=repo_id, revision=revision, query=query, paths=scope, limit=limit
                )
                return [item for item in matches if item["path"] in wanted], more
        return await search(
            repo_id=repo_id, revision=revision, query=query, paths=scope, limit=limit
        )

    async def canonical_file_history(
        self, *, repo_id: str, branch: str, path: str, limit: int = 25
    ) -> list[dict[str, Any]]:
        rows = [row for row in self._rows if repo_id == self._repo_id and row.matches(path)]
        if any(row.before is None for row in rows):
            return []
        history = await self._storage.canonical_file_history(
            repo_id=repo_id, branch=branch, path=path, limit=limit
        )
        shown = [
            item
            for item in history
            # Each entry is a version, last changed when its commit was made.
            if all(_since(item.get("date"), row.before) for row in rows)
        ]
        # A deletion alone would only say that hidden versions came before it.
        return shown if any(item.get("state") != "deleted" for item in shown) else []

    # One file at a revision. Each answers as its CodeStorage method does for a missing file.

    async def read_canonical_artifact(self, *, repo_id: str, commit_sha: str, path: str) -> bytes:
        if await self._hides(repo_id, path, commit_sha):
            raise FileNotAtRevision
        return await self._storage.read_canonical_artifact(
            repo_id=repo_id, commit_sha=commit_sha, path=path
        )

    async def read_canonical_artifact_if_exists(
        self, *, repo_id: str, commit_sha: str, path: str
    ) -> bytes | None:
        if await self._hides(repo_id, path, commit_sha):
            return None
        return await self._storage.read_canonical_artifact_if_exists(
            repo_id=repo_id, commit_sha=commit_sha, path=path
        )

    async def read_bounded_project_file(
        self, *, repo_id: str, commit_sha: str, path: str, max_bytes: int
    ) -> bytes | None:
        if await self._hides(repo_id, path, commit_sha):
            return None
        return await self._storage.read_bounded_project_file(
            repo_id=repo_id, commit_sha=commit_sha, path=path, max_bytes=max_bytes
        )

    async def read_output_destination(
        self, *, repo_id: str, revision: str, path: str
    ) -> tuple[str, bytes] | None:
        if await self._hides(repo_id, path, revision):
            return None
        return await self._storage.read_output_destination(
            repo_id=repo_id, revision=revision, path=path
        )

    async def read_project_media(self, *, repo_id: str, revision: str, path: str) -> bytes:
        if await self._hides(repo_id, path, revision):
            raise ValueError("The selected media file is missing.")
        return await self._storage.read_project_media(repo_id=repo_id, revision=revision, path=path)

    async def read_workflow_resource(self, *, repo_id: str, commit_sha: str, path: str) -> bytes:
        if await self._hides(repo_id, path, commit_sha):
            raise ValueError("declared workflow resource is missing")
        return await self._storage.read_workflow_resource(
            repo_id=repo_id, commit_sha=commit_sha, path=path
        )

    async def read_procedure_checkpoint(
        self, *, repo_id: str, revision: str, path: str, binary: bool = False
    ) -> bytes:
        if await self._hides(repo_id, path, revision):
            raise ValueError("procedure checkpoint has no declared output")
        return await self._storage.read_procedure_checkpoint(
            repo_id=repo_id, revision=revision, path=path, binary=binary
        )

    async def read_ephemeral_artifact(self, *, repo_id: str, branch: str, path: str) -> bytes:
        # A branch names no version to date, so any row that matches hides the file.
        if await self._hides(repo_id, path, None):
            raise FileNotAtRevision
        return await self._storage.read_ephemeral_artifact(
            repo_id=repo_id, branch=branch, path=path
        )

    # Changes that would bring a hidden version back as a new, readable one.

    async def commit_project_changes(
        self, *, repo_id: str, expected_head_sha: str, changes: Any, **values: Any
    ) -> tuple[str, tuple[str, ...]]:
        for change in changes:
            if change.operation in {"rename", "delete"} and await self._hides(
                repo_id, change.path, expected_head_sha
            ):
                raise ValueError(f"project file does not exist: {change.path}")
        return await self._storage.commit_project_changes(
            repo_id=repo_id, expected_head_sha=expected_head_sha, changes=changes, **values
        )

    async def revert_latest_project_commit(
        self, *, repo_id: str, commit_sha: str, **values: Any
    ) -> tuple[str, tuple[str, ...]]:
        if repo_id == self._repo_id:
            parent, paths = await self._storage.versions_an_undo_restores(
                repo_id=repo_id, branch=values["branch"], commit_sha=commit_sha
            )
            if parent is not None and await self.hidden(paths, parent):
                raise ValueError("current project revision has no restorable parent")
        return await self._storage.revert_latest_project_commit(
            repo_id=repo_id, commit_sha=commit_sha, **values
        )


def missing(exc: BaseException) -> bool:
    """Whether storage's error says the file or the revision isn't there."""
    status = getattr(exc, "status_code", None) or getattr(
        getattr(exc, "response", None), "status_code", None
    )
    return isinstance(exc, LookupError) or status == 404


async def shown_run(storage: Any, run: Any) -> Any:
    """The run without the parts of its task diff that quote a hidden version, before or after
    the task's change. `storage` is the reader's."""
    diff = getattr(run, "task_diff", None)
    if not isinstance(storage, ReaderStorage) or not diff or not diff.get("files"):
        return run
    before, after = diff.get("base_sha"), run.canonical_commit_sha or diff.get("source_revision")
    files = []
    for item in diff["files"]:
        state, path = item.get("state"), item["path"]
        if state != "added" and await storage.hides(item.get("old_path") or path, before):
            continue
        if state != "deleted" and await storage.hides(path, after):
            continue
        files.append(item)
    if len(files) == len(diff["files"]):
        return run
    return replace(run, task_diff={**diff, "files": files})


def _since(date: Any, before: datetime | None) -> bool:
    if isinstance(date, str):
        try:
            date = datetime.fromisoformat(date)
        except ValueError:
            return False
    return (
        isinstance(date, datetime)
        and date.tzinfo is not None
        and before is not None
        and date >= before
    )


def _in_scope(path: str, scope: list[str] | None) -> bool:
    """Whether a search scope (a file, a folder or a git glob) takes in this file."""
    return not scope or any(
        path == item or path.startswith(f"{item.rstrip('/')}/") or fnmatchcase(path, item)
        for item in scope
    )


def _covering(wanted: set[str], present: list[str]) -> list[str]:
    """The fewest files and folders that hold every wanted file and no other one present."""
    mixed = {
        "/".join(parts[:depth])
        for path in present
        if path not in wanted
        for parts in [path.split("/")]
        for depth in range(1, len(parts))
    }
    cover = set()
    for path in wanted:
        parts = path.split("/")
        cover.add(
            next(
                (
                    folder
                    for depth in range(1, len(parts))
                    if (folder := "/".join(parts[:depth])) not in mixed
                ),
                path,
            )
        )
    return sorted(cover)
