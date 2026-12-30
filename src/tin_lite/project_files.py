from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal, NoReturn
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from tin_lite.code_storage import CodeStorage, ProjectStateChangedError
from tin_lite.db import Database
from tin_lite.domain import Project, SideEffectConflictError
from tin_lite.hidden_files import reader_storage

MAX_PROJECT_FILE_CHANGES = 50
MAX_PROJECT_FILE_EDITS = 50
EDIT_TRIES = 4
# A runaway guard, well above the largest files teams keep here (tracker files and CSV
# exports run to a few MB).
MAX_PROJECT_FILE_BYTES = 16_000_000
MAX_PROJECT_FILE_PATH_BYTES = 512
MAX_PROJECT_FILE_MESSAGE_BYTES = 240
_PROTECTED_NAMES = frozenset(
    {
        ".git",
        ".gitmodules",
        "auth.json",
        "credentials.json",
        "id_rsa",
        "id_ed25519",
    }
)
_PROTECTED_SUFFIXES = frozenset({".key", ".pem", ".p12", ".pfx"})
# Credential shapes precise enough to refuse on sight. A project file is read by every run
# and by the founder's agent, so a token in one is a leak, not a note. Kept to formats with
# a fixed prefix or a key/value assignment with a long opaque value; prose never matches.
_CREDENTIAL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("a private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("an AWS access key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    (
        "a GitHub token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})"),
    ),
    ("a Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("a Stripe or Clerk secret key", re.compile(r"\b[rs]k_(?:live|test)_[A-Za-z0-9]{16,}")),
    ("an OpenAI key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}")),
    ("a Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    (
        "a secret assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|secret[_-]?key|client[_-]?secret|access[_-]?token|"
            r"auth[_-]?token|password|passwd)\b['\"]?\s*[:=]\s*['\"]?[A-Za-z0-9_.\-/+=]{16,}"
        ),
    ),
)


def credential_findings(content: str) -> list[str]:
    """What kind of credential a text appears to hold; empty when it looks clean."""
    return [kind for kind, pattern in _CREDENTIAL_PATTERNS if pattern.search(content)]


class ProjectFileError(RuntimeError):
    pass


class StaleProjectRevisionError(ProjectFileError):
    pass


@dataclass(frozen=True)
class ProjectFileMutation:
    operation: str
    path: str
    content: str | bytes | None = None
    new_path: str | None = None
    # edit only: (old, new) pairs, each old text found exactly once, applied in order.
    edits: tuple[tuple[str, str], ...] | None = None

    def payload(self) -> dict[str, Any]:
        """The request as fingerprinted; a change without edits keeps its earlier shape."""
        data = dict(self.__dict__)
        if data["edits"] is None:
            del data["edits"]
        return data


class TextEditInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    old: str = Field(min_length=1)
    new: str


class ProjectFileMutationInput(BaseModel):
    """One project file change as a client sends it over HTTP or MCP.

    upsert replaces the whole file at path with content; delete takes only path; rename moves
    path to new_path; edit replaces exact old text with new text in an existing file. Unknown
    keys are rejected so a wrong shape fails with the field named.
    """

    model_config = ConfigDict(extra="forbid")

    operation: Literal["upsert", "delete", "rename", "edit"]
    path: str = Field(min_length=1, max_length=MAX_PROJECT_FILE_PATH_BYTES)
    content: str | None = None
    new_path: str | None = Field(default=None, min_length=1, max_length=MAX_PROJECT_FILE_PATH_BYTES)
    edits: list[TextEditInput] | None = Field(
        default=None, min_length=1, max_length=MAX_PROJECT_FILE_EDITS
    )


@dataclass(frozen=True)
class ProjectFileCommitResult:
    project_id: UUID
    request_id: UUID
    revision: str
    changed_paths: tuple[str, ...]
    operation: str
    replayed: bool = False


def safe_project_file_path(path: str) -> bool:
    if (
        not path
        or len(path.encode()) > MAX_PROJECT_FILE_PATH_BYTES
        or path.startswith("/")
        or "\\" in path
        or "\x00" in path
    ):
        return False
    # Split the raw string: PurePosixPath collapses "a//b", "./a", "a/./b" and "a/", which
    # code.storage does not, so a path that only looks safe after normalizing is refused.
    parts = path.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        return False
    for part in parts:
        lowered = part.casefold()
        if (
            lowered in _PROTECTED_NAMES
            or lowered == ".env"
            or lowered.startswith(".env.")
            or PurePosixPath(lowered).suffix in _PROTECTED_SUFFIXES
        ):
            return False
    return True


def safe_project_search_path(path: str) -> bool:
    """A search scope: a project file or directory, never git pathspec magic like :(icase)."""
    return (
        isinstance(path, str)
        and not path.startswith(":")
        and safe_project_file_path(path.removesuffix("/"))
    )


def normalize_project_file_mutations(
    changes: list[dict[str, Any]] | tuple[ProjectFileMutation, ...],
) -> tuple[ProjectFileMutation, ...]:
    if not changes or len(changes) > MAX_PROJECT_FILE_CHANGES:
        raise ValueError(f"provide 1-{MAX_PROJECT_FILE_CHANGES} project file changes")
    normalized: list[ProjectFileMutation] = []
    touched: set[str] = set()
    total_bytes = 0
    for raw in changes:
        item = raw if isinstance(raw, ProjectFileMutation) else ProjectFileMutation(**raw)
        if item.operation not in {"upsert", "delete", "rename", "edit"}:
            raise ValueError("project file operation must be upsert, delete, rename, or edit")
        if not safe_project_file_path(item.path):
            raise ValueError(f"unsafe or protected project path: {item.path}")
        if item.operation != "edit" and item.edits is not None:
            raise ValueError("only an edit takes edits")
        paths = [item.path]
        if item.operation == "edit":
            item = _normalize_edit(item)
            total_bytes += sum(len(new.encode()) for _, new in item.edits or ())
        elif item.operation == "upsert":
            if not isinstance(item.content, str) or item.new_path is not None:
                raise ValueError("upsert requires UTF-8 text content and no new_path")
            found = credential_findings(item.content)
            if found:
                raise ValueError(
                    f"project file {item.path} appears to contain {found[0]}; remove the "
                    "credential and commit the rest"
                )
            total_bytes += len(item.content.encode())
        elif item.operation == "delete":
            if item.content is not None or item.new_path is not None:
                raise ValueError("delete accepts only path")
        else:
            if item.content is not None or not isinstance(item.new_path, str):
                raise ValueError("rename requires path and new_path")
            if item.new_path == item.path or not safe_project_file_path(item.new_path):
                raise ValueError("rename destination is unsafe or unchanged")
            paths.append(item.new_path)
        if any(path in touched for path in paths):
            raise ValueError("a project path may appear in only one change")
        touched.update(paths)
        normalized.append(item)
    if total_bytes > MAX_PROJECT_FILE_BYTES:
        raise ValueError(f"project file changes exceed {MAX_PROJECT_FILE_BYTES} UTF-8 bytes")
    return tuple(normalized)


def _normalize_edit(item: ProjectFileMutation) -> ProjectFileMutation:
    if item.content is not None or item.new_path is not None:
        raise ValueError("edit takes path and edits, not content or new_path")
    raw = list(item.edits or ())
    if not raw or len(raw) > MAX_PROJECT_FILE_EDITS:
        raise ValueError(f"edit requires 1-{MAX_PROJECT_FILE_EDITS} edits, each {{old, new}}")
    edits: list[tuple[str, str]] = []
    for pair in raw:
        old, new = (pair.get("old"), pair.get("new")) if isinstance(pair, dict) else pair
        if not isinstance(old, str) or not old or not isinstance(new, str):
            raise ValueError("each edit needs the exact old text and its new text")
        if old == new:
            raise ValueError("an edit's new text is the same as its old text")
        if found := credential_findings(new):
            raise ValueError(
                f"an edit to {item.path} appears to contain {found[0]}; remove the "
                "credential and commit the rest"
            )
        edits.append((old, new))
    return ProjectFileMutation("edit", item.path, edits=tuple(edits))


def apply_text_edits(path: str, text: str, edits, revision: str) -> str:
    """Each old text must appear exactly once in the file as the earlier edits left it."""
    for number, (old, new) in enumerate(edits, 1):
        count = text.count(old)
        if count == 0:
            raise ValueError(
                f"edit {number} to {path}: its old text isn't in the file at revision "
                f"{revision}. Read the file again and copy the text exactly."
            )
        if count > 1:
            raise ValueError(
                f"edit {number} to {path}: its old text appears {count} times. Add "
                "surrounding text so it matches once."
            )
        text = text.replace(old, new, 1)
    if len(text.encode()) > MAX_PROJECT_FILE_BYTES:
        raise ValueError(f"{path} would exceed {MAX_PROJECT_FILE_BYTES} UTF-8 bytes")
    return text


def project_file_request_fingerprint(
    *, operation: str, expected_revision: str, payload: Any
) -> str:
    canonical = json.dumps(
        {
            "operation": operation,
            "expected_revision": expected_revision,
            "payload": payload,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


class ProjectFileService:
    def __init__(self, *, database: Database, storage: CodeStorage, settings: Any = None) -> None:
        self._database = database
        self._storage = storage
        # Only for telling the Tin team apart (hidden_files.py); without it nobody is.
        self._settings = settings

    async def _reader(self, project: Project, clerk_user_id: str) -> Any:
        """Project files as this member can read them: a file hidden from them can't be edited,
        renamed, deleted or brought back by an undo."""
        return await reader_storage(
            self._database,
            self._storage,
            self._settings,
            project=project,
            clerk_user_id=clerk_user_id,
        )

    async def upload(
        self,
        *,
        project: Project,
        actor_clerk_user_id: str,
        client_id: str | None,
        request_id: UUID,
        expected_revision: str,
        path: str,
        content: bytes,
        media_type: str,
    ) -> dict:
        from tin_lite.project_media import validate_media

        metadata = validate_media(path, content, media_type)
        if not re.fullmatch(r"[0-9a-f]{40}", expected_revision):
            raise ValueError("expected_revision must be a commit SHA")
        fingerprint = project_file_request_fingerprint(
            operation="commit",
            expected_revision=expected_revision,
            payload={"path": path, "sha256": hashlib.sha256(content).hexdigest(), **metadata},
        )
        async with self._database.project_file_change_lock(
            project_id=project.id, request_id=request_id
        ):
            existing = await self._database.get_project_file_change(
                project_id=project.id, request_id=request_id
            )
            replay = self._replay(existing, fingerprint=fingerprint)
            if replay is not None:
                return {"path": path, "revision": replay.revision, **metadata}
            await self._database.start_project_file_change(
                project_id=project.id,
                request_id=request_id,
                actor_clerk_user_id=actor_clerk_user_id,
                client_id=client_id,
                operation="commit",
                request_fingerprint=fingerprint,
                expected_head_sha=expected_revision,
            )
            try:
                revision, changed = await self._storage.commit_project_changes(
                    repo_id=project.state_repo_id,
                    branch=project.canonical_branch,
                    expected_head_sha=expected_revision,
                    request_id=str(request_id),
                    message=f"Upload {path}",
                    changes=(ProjectFileMutation("upsert", path, content),),
                )
            except RuntimeError as exc:
                if "changed" in str(exc):
                    raise StaleProjectRevisionError(
                        "Files changed; refresh and try again."
                    ) from exc
                raise
            await self._database.complete_project_file_change(
                project_id=project.id,
                request_id=request_id,
                commit_sha=revision,
                changed_paths=list(changed),
                actor_clerk_user_id=actor_clerk_user_id,
                client_id=client_id,
                message=f"Uploaded {path}",
                operation="commit",
            )
            return {"path": path, "revision": revision, **metadata}

    async def commit(
        self,
        *,
        project: Project,
        actor_clerk_user_id: str,
        client_id: str | None,
        request_id: UUID,
        expected_revision: str,
        message: str,
        changes: list[dict[str, Any]] | tuple[ProjectFileMutation, ...],
        log_writer: bool = False,
    ) -> ProjectFileCommitResult:
        """`log_writer` is for Tin's own render of log.md from the project's log rows."""
        if len(expected_revision) != 40:
            raise ValueError("expected_revision must be a 40-character commit SHA")
        normalized_message = " ".join(message.split()).strip()
        if (
            not normalized_message
            or len(normalized_message.encode()) > MAX_PROJECT_FILE_MESSAGE_BYTES
        ):
            raise ValueError(f"message must contain 1-{MAX_PROJECT_FILE_MESSAGE_BYTES} UTF-8 bytes")
        normalized = normalize_project_file_mutations(changes)
        await self._refuse_pending_proposal_edits(project, normalized)
        if not log_writer:
            await self._refuse_log_edits(project, normalized)
        payload = [item.payload() for item in normalized]
        fingerprint = project_file_request_fingerprint(
            operation="commit", expected_revision=expected_revision, payload=payload
        )
        async with self._database.project_file_change_lock(
            project_id=project.id, request_id=request_id
        ):
            existing = await self._database.get_project_file_change(
                project_id=project.id, request_id=request_id
            )
            replay = self._replay(existing, fingerprint=fingerprint)
            if replay is not None:
                return replay
            await self._database.start_project_file_change(
                project_id=project.id,
                request_id=request_id,
                actor_clerk_user_id=actor_clerk_user_id,
                client_id=client_id,
                operation="commit",
                request_fingerprint=fingerprint,
                expected_head_sha=expected_revision,
            )
            try:
                reader = await self._reader(project, actor_clerk_user_id)
                if any(item.operation == "edit" for item in normalized):
                    revision, changed_paths = await self._commit_edits(
                        reader,
                        project,
                        expected_revision,
                        request_id,
                        normalized_message,
                        normalized,
                    )
                else:
                    revision, changed_paths = await reader.commit_project_changes(
                        repo_id=project.state_repo_id,
                        branch=project.canonical_branch,
                        expected_head_sha=expected_revision,
                        request_id=str(request_id),
                        message=normalized_message,
                        changes=normalized,
                    )
            except Exception as exc:
                await self._fail(project_id=project.id, request_id=request_id, exc=exc)
            await self._database.complete_project_file_change(
                project_id=project.id,
                request_id=request_id,
                commit_sha=revision,
                changed_paths=list(changed_paths),
                actor_clerk_user_id=actor_clerk_user_id,
                client_id=client_id,
                message=normalized_message,
                operation="commit",
            )
            return ProjectFileCommitResult(
                project_id=project.id,
                request_id=request_id,
                revision=revision,
                changed_paths=changed_paths,
                operation="commit",
            )

    async def _commit_edits(
        self,
        storage: Any,
        project: Project,
        expected_revision: str,
        request_id: UUID,
        message: str,
        changes,
    ) -> tuple[str, tuple[str, ...]]:
        """Edits apply to the current head, not to expected_revision: an edit whose old text
        is still there lands even when someone else committed since, so two agents changing
        different parts of company.md don't collide. A commit that also upserts, deletes or
        renames keeps the strict expected_revision check."""
        only_edits = all(item.operation == "edit" for item in changes)
        for attempt in range(EDIT_TRIES):
            paths, head = await storage.list_canonical_files(
                repo_id=project.state_repo_id, branch=project.canonical_branch
            )
            if not only_edits and head != expected_revision:
                raise ProjectStateChangedError("canonical project state changed before file commit")
            resolved = tuple(
                [
                    await self._apply_edits(storage, project, head, set(paths), item)
                    if item.operation == "edit"
                    else item
                    for item in changes
                ]
            )
            try:
                return await storage.commit_project_changes(
                    repo_id=project.state_repo_id,
                    branch=project.canonical_branch,
                    expected_head_sha=head,
                    request_id=str(request_id),
                    message=message,
                    changes=resolved,
                )
            except ProjectStateChangedError:
                if not only_edits or attempt == EDIT_TRIES - 1:
                    raise
        raise AssertionError("unreachable")

    async def _apply_edits(
        self, storage: Any, project: Project, head: str, paths: set[str], item: ProjectFileMutation
    ) -> ProjectFileMutation:
        if item.path not in paths:
            raise ValueError(
                f"{item.path} doesn't exist at revision {head}; edit changes an existing "
                "file, upsert creates one"
            )
        data = await storage.read_canonical_artifact(
            repo_id=project.state_repo_id, commit_sha=head, path=item.path
        )
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"{item.path} isn't UTF-8 text; edit works on text files") from exc
        return ProjectFileMutation(
            "upsert", item.path, apply_text_edits(item.path, text, item.edits or (), head)
        )

    async def _refuse_pending_proposal_edits(self, project: Project, changes) -> None:
        """A brand or style proposal waiting in Decisions changes only through its revision
        route, which validates it and records who revised it (capture_revisions.py)."""
        from tin_lite.capture_revisions import TOOL, pending_owner

        paths = {path for item in changes for path in (item.path, item.new_path) if path}
        if owner := await pending_owner(self._database, self._storage, project.id, paths):
            raise ValueError(
                "This file is a proposal waiting in Decisions. Revise it with "
                f"{TOOL} (run_id {owner}) so Tin checks it, or approve or discard it there."
            )

    async def _refuse_log_edits(self, project: Project, changes) -> None:
        """A project's log.md is rendered from its log rows (work_log.py) once it has them;
        lines go in with log_work, so no edit to the file can drop someone else's."""
        from tin_lite.work_log import LOG_PATH, has_log

        paths = {path for item in changes for path in (item.path, item.new_path) if path}
        if LOG_PATH in paths and await has_log(self._database, project.id):
            raise ValueError(
                "log.md is written by Tin from the project's log. Add lines with log_work "
                "(one call per piece of work, no file read needed) and read them with read_log."
            )

    async def revert_latest(
        self,
        *,
        project: Project,
        actor_clerk_user_id: str,
        client_id: str | None,
        request_id: UUID,
        commit_sha: str,
        expected_revision: str,
    ) -> ProjectFileCommitResult:
        if len(commit_sha) != 40 or len(expected_revision) != 40:
            raise ValueError("commit revisions must be 40-character SHAs")
        fingerprint = project_file_request_fingerprint(
            operation="revert",
            expected_revision=expected_revision,
            payload={"commit_sha": commit_sha},
        )
        async with self._database.project_file_change_lock(
            project_id=project.id, request_id=request_id
        ):
            existing = await self._database.get_project_file_change(
                project_id=project.id, request_id=request_id
            )
            replay = self._replay(existing, fingerprint=fingerprint)
            if replay is not None:
                return replay
            await self._database.start_project_file_change(
                project_id=project.id,
                request_id=request_id,
                actor_clerk_user_id=actor_clerk_user_id,
                client_id=client_id,
                operation="revert",
                request_fingerprint=fingerprint,
                expected_head_sha=expected_revision,
            )
            try:
                reader = await self._reader(project, actor_clerk_user_id)
                revision, changed_paths = await reader.revert_latest_project_commit(
                    repo_id=project.state_repo_id,
                    branch=project.canonical_branch,
                    commit_sha=commit_sha,
                    expected_head_sha=expected_revision,
                    request_id=str(request_id),
                )
            except Exception as exc:
                await self._fail(project_id=project.id, request_id=request_id, exc=exc)
            await self._database.complete_project_file_change(
                project_id=project.id,
                request_id=request_id,
                commit_sha=revision,
                changed_paths=list(changed_paths),
                actor_clerk_user_id=actor_clerk_user_id,
                client_id=client_id,
                message=f"Undo {commit_sha[:8]}",
                operation="revert",
            )
            return ProjectFileCommitResult(
                project_id=project.id,
                request_id=request_id,
                revision=revision,
                changed_paths=changed_paths,
                operation="revert",
            )

    async def _fail(self, *, project_id: UUID, request_id: UUID, exc: Exception) -> NoReturn:
        """Record why a change did not land, by exception type, and raise it for the caller.

        Every failure is recorded, so no request is left looking in flight; a retry with the
        same request ID starts again, and storage reconciles a commit that did land.
        """
        if isinstance(exc, ValueError):
            error_code = "invalid"
        elif isinstance(exc, ProjectStateChangedError):
            error_code = "stale_revision"
        else:
            error_code = "storage_failed"
        await self._database.fail_project_file_change(
            project_id=project_id, request_id=request_id, error_code=error_code
        )
        if error_code == "stale_revision":
            raise StaleProjectRevisionError(str(exc)) from exc
        raise exc

    @staticmethod
    def _replay(
        existing: dict[str, Any] | None, *, fingerprint: str
    ) -> ProjectFileCommitResult | None:
        if existing is None:
            return None
        if existing["request_fingerprint"] != fingerprint:
            raise SideEffectConflictError("project file request ID belongs to different changes")
        if existing["status"] != "completed" or not existing.get("commit_sha"):
            return None
        summary = existing.get("summary") or {}
        return ProjectFileCommitResult(
            project_id=existing["project_id"],
            request_id=existing["request_id"],
            revision=existing["commit_sha"],
            changed_paths=tuple(summary.get("changed_paths", [])),
            operation=existing["operation"],
            replayed=True,
        )
