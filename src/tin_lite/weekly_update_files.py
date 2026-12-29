"""Where a weekly update's working files live, and how its writer gets them.

The client's project holds what the client may read: update.md, chart.json, chart.png and the
config. The working files are the team's: the pack the writer reads (with the client's calls,
the Work board and Slack in it), the writer's own document, notes.md and update.json. They live
in the team project (`TIN_LITE_WORK_TEAM_PROJECT_ID`) under
`client-work/<client slug>/weekly-update/<Monday>/`.

`choose` settles that folder once, when the run pins its week, and every step after it reads the
pinned answer. Without a team project the working files stay beside the update, and the pack
leaves out what only the team has (weekly_update.TEAM_SOURCES).

The writer runs in the client's project, on that project's checkout and connections, so the pack
reaches its sandbox as a read-only folder Tin unpacks beside the checkout, the way a connected
repository does (`workspace_references`). Its document comes back through the run's checkpoint;
`publish` commits it to the working folder, and the writer's run names no file at all.
"""

from __future__ import annotations

import io
import tarfile
from datetime import date
from typing import Any
from uuid import UUID

from tin_lite import weekly_update as wu
from tin_lite.procedures import reference_path
from tin_lite.weekly_update import WRITER_KEY

# A GitHub owner never starts with an underscore, so no connected repository is ever here.
PACK_REFERENCE = "_tin/weekly-update"
PACK_DIR = reference_path(PACK_REFERENCE)
PACK_FILE_BYTES = 500_000
PACK_BYTES = 6_000_000
# What the writer's run says in the client's project: Tin's words, never the writer's.
WRITER_SUMMARY = "The update is written. Tin checks it before anything is posted."


async def client_slug(db, settings, project_id: UUID) -> str | None:
    """The client's Work board slug, or `tin` for the team's own project."""
    team = getattr(settings, "work_team_project_id", None)
    if team is not None and project_id == team:
        return "tin"
    return await db.pool.fetchval("SELECT slug FROM work_clients WHERE project_id = $1", project_id)


async def choose(db, settings, project_id: UUID, start: date) -> dict[str, Any]:
    """The working folder: {"project_id", "folder", "team"}."""
    team = getattr(settings, "work_team_project_id", None)
    if team is None:
        return {"project_id": str(project_id), "folder": wu.folder(start), "team": False}
    slug = await client_slug(db, settings, project_id) or f"project-{project_id}"
    return {"project_id": str(team), "folder": wu.team_folder(slug, start), "team": True}


async def working_folder(db, settings, run_id: UUID) -> dict[str, Any]:
    """The folder a weekly update run pinned; settled now for one pinned before runs kept it."""
    prepared = await db.get_effect(f"weekly:{run_id}:prepare")
    if prepared is None or prepared.status != "completed":
        raise ValueError("The weekly update's week was never prepared.")
    pinned = prepared.result or {}
    if isinstance(pinned.get("files"), dict):
        return pinned["files"]
    run = await db.get_run(run_id)
    return await choose(db, settings, run.project_id, date.fromisoformat(pinned["week_start"]))


async def project_of(db, folder: dict[str, Any]):
    project = await db.get_project(UUID(folder["project_id"]))
    if project is None:
        raise RuntimeError("The project that keeps the weekly update's working files is missing.")
    return project


# The writer's run.


def _parent(run) -> UUID:
    return UUID(str((run.input or {}).get("parent_run_id")))


async def team_folder_for(db, settings, run, workflow_key: str) -> dict[str, Any] | None:
    """The team's folder this procedure run's document belongs in; None for every other run,
    whose result goes to its own project."""
    if workflow_key != WRITER_KEY:
        return None
    folder = await working_folder(db, settings, _parent(run))
    return folder if folder["team"] else None


def writer_path(folder: dict[str, Any], run_id) -> str:
    return f"{folder['folder']}/writer-{run_id}.md"


async def pack_archive(db, storage, run) -> bytes:
    """The parent's pack as committed, as the archive the writer's sandbox unpacks."""
    parent = await db.get_run(_parent(run))
    packed = await db.get_effect(f"weekly:{parent.id}:pack")
    if packed is None or packed.status != "completed":
        raise RuntimeError("The week's data is missing.")
    result = packed.result or {}
    # A pack committed before the working files had their own folder is in the run's project.
    project = await db.get_project(UUID(str(result.get("project_id") or parent.project_id)))
    out, total = io.BytesIO(), 0
    with tarfile.open(fileobj=out, mode="w:gz") as archive:
        for name, path in sorted(result["paths"].items()):
            content = await storage.read_canonical_artifact(
                repo_id=project.state_repo_id,
                commit_sha=result["canonical_commit_sha"],
                path=path,
            )
            total += len(content)
            if len(content) > PACK_FILE_BYTES or total > PACK_BYTES or "/" in name:
                raise ValueError("The week's data is larger than the writer's sandbox takes.")
            entry = tarfile.TarInfo(name)
            entry.size, entry.mode = len(content), 0o644
            archive.addfile(entry, io.BytesIO(content))
    return out.getvalue()


def pack_instruction(week_start: str) -> str:
    """The brief's line on where the pack is. An update saved on an earlier version names the
    folder the pack used to be in."""
    return (
        f"\n\nTHE WEEK'S DATA:\nThe pack is the read-only folder `{PACK_DIR}/`. Wherever these "
        f"instructions or a skill name `reports/weekly-update/{week_start}/pack/`, or that path "
        f"with `<week_start>`, read `{PACK_DIR}/` instead."
    )


async def writer_document(db, storage, child, project) -> bytes:
    """What a finished writer wrote, from the working folder, or from the run's own project for
    a writer that finished before it had one."""
    receipt = await db.get_effect(f"{child.id}:procedure_canonical_commit")
    kept = ((receipt.result or {}) if receipt else {}).get("team_output")
    if isinstance(kept, dict):
        home = await db.get_project(UUID(kept["project_id"]))
        repo, sha, path = home.state_repo_id, kept["revision"], kept["path"]
    elif child.artifact_path and child.canonical_commit_sha:
        repo, sha, path = project.state_repo_id, child.canonical_commit_sha, child.artifact_path
    else:
        return b""
    return await storage.read_canonical_artifact(repo_id=repo, commit_sha=sha, path=path)
