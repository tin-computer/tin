"""Agent Recs: where coding agents recommend a project, read from the project's own files.

The Tin team researches how Claude Code and Codex answer a client's buyer questions and writes
the findings as JSON under `agent-recs/` in the client's project. The dashboard's Agent Recs tab
shows once `agent-recs/recs.json` exists and renders every page that file lists. Nothing here is
stored in Postgres: an agent changes the page by committing the files (commit_project_changes or
prepare_file_upload), with no deploy. See docs/agent-recs.md for the file format.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from tin_lite.hidden_files import ReaderStorage

ROOT = "agent-recs"
MANIFEST = f"{ROOT}/recs.json"
# A project's listing is read again after this many seconds, so a commit shows on the next
# load without every dashboard visit listing the repository.
SNAPSHOT_SECONDS = 10

_snapshots: dict[str, tuple[float, str, tuple[str, ...]]] = {}


def _problem(error: ValueError) -> str:
    if isinstance(error, json.JSONDecodeError):
        return f"{MANIFEST} isn't valid JSON (line {error.lineno}, column {error.colno})."
    return f"{MANIFEST} {error}"


def parse_manifest(body: bytes) -> dict[str, Any]:
    """The manifest as the page reads it. Only its shape is checked here: an object with a
    list of pages, each with an id and a name. Everything else is the page's to read."""
    try:
        value = json.loads(body.decode("utf-8"))
    except UnicodeDecodeError:
        raise ValueError("isn't UTF-8 text.") from None
    if not isinstance(value, dict):
        raise ValueError("must hold one JSON object.")
    pages = value.get("pages")
    if not isinstance(pages, list) or not pages:
        raise ValueError('needs "pages": a list of the pages to show.')
    for index, page in enumerate(pages):
        if not isinstance(page, dict) or not isinstance(page.get("id"), str) or not page["id"]:
            raise ValueError(f'page {index + 1} needs an "id".')
        if not isinstance(page.get("name"), str) or not page["name"]:
            raise ValueError(f'page "{page["id"]}" needs a "name".')
    return value


async def _listing(storage, project) -> tuple[str, tuple[str, ...]]:
    repo = project.state_repo_id
    hit = _snapshots.get(repo)
    if hit and time.monotonic() - hit[0] < SNAPSHOT_SECONDS:
        return hit[1], hit[2]
    paths, revision = await storage.list_canonical_files(
        repo_id=repo, branch=project.canonical_branch
    )
    files = tuple(sorted(p for p in paths if p.startswith(f"{ROOT}/")))
    _snapshots[repo] = (time.monotonic(), revision, files)
    return revision, files


async def agent_recs(storage, project, *, reader=None) -> dict[str, Any]:
    """The tab's starting point: the revision every file is read at, the JSON files under
    agent-recs/ and the parsed manifest. `recs` is None when the project has none, and
    `problem` says why when the manifest is there but can't be read. `reader` is the storage as
    one person may read it; the listing is shared by everyone who opens the tab."""
    revision, files = await _listing(storage, project)
    if isinstance(reader, ReaderStorage):
        hidden = await reader.hidden(files, revision)
        files = tuple(path for path in files if path not in hidden)
    if MANIFEST not in files:
        return {"revision": revision, "files": [], "recs": None}
    body = await storage.read_canonical_artifact(
        repo_id=project.state_repo_id, commit_sha=revision, path=MANIFEST
    )
    json_files = [path for path in files if path.endswith(".json")]
    try:
        recs = parse_manifest(body)
    except ValueError as error:
        return {"revision": revision, "files": json_files, "recs": None, "problem": _problem(error)}
    return {"revision": revision, "files": json_files, "recs": recs}


# ---- files from an agent recs artifact page ------------------------------------------------------
# The research pipeline also writes a standalone page that holds its data as `const D = {...},
# C = {...}` and its pages as `const STEPS0 = [...]`. These turn one into the agent-recs/ files.

PAGE_IDS = (
    "mcp-test",
    "search-demand",
    "open-groups",
    "volume-and-ease",
    "simulated-interventions",
    "interventions",
    "mentions-to-win",
    "process-setup",
)
DEFAULT_AGENTS = [{"key": "claude", "name": "Claude Code"}, {"key": "codex", "name": "Codex"}]
# prepare_file_upload takes text files up to 1 MB; a part stays well under it.
MAX_PART_BYTES = 900_000

_STEP = re.compile(
    r"\{\s*id:\s*'(?P<id>[^']+)',\s*name:\s*'(?P<name>[^']+)'"
    r"(?:,\s*state:\s*'(?P<state>[^']*)')?(?:,\s*tip:\s*'(?P<tip>(?:[^'\\]|\\.)*)')?"
)


def _object_after(text: str, marker: str) -> Any:
    start = text.find(marker)
    if start < 0:
        raise ValueError(f"the page has no {marker.strip()}")
    value, _ = json.JSONDecoder().raw_decode(text, start + len(marker))
    return value


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n"


def _parts(rows: list, limit: int) -> list[list]:
    parts: list[list] = [[]]
    size = 0
    for row in rows:
        width = len(_dump(row).encode()) + 1
        if parts[-1] and size + width > limit:
            parts.append([])
            size = 0
        parts[-1].append(row)
        size += width
    return parts


def files_from_artifact(html: str, *, part_bytes: int = MAX_PART_BYTES) -> dict[str, str]:
    """Every agent-recs/ file for one artifact page, path to text. Pages Tin doesn't render
    (Technical setup among them) are left out; Mentions to win's rows split into parts."""
    data = _object_after(html, "const D = ")
    copy = _object_after(html, "C = ")
    listed = re.search(r"const STEPS0? = \[", html)
    steps = _STEP.finditer(html[listed.end() : html.find("];", listed.end())]) if listed else ()
    pages = []
    for step in steps:
        if step["id"] not in PAGE_IDS:
            continue
        page = {"id": step["id"], "name": step["name"]}
        if step["state"]:
            page["state"] = step["state"]
        if step["tip"]:
            page["tip"] = step["tip"].replace("\\'", "'")
        pages.append(page)
    if not pages:
        raise ValueError("the page lists none of the pages Tin shows")
    title = re.search(r"<title>([^<]*)</title>", html)
    mentions = data.pop("MW", None) or {}
    brand = data.get("MW_BRAND") or (title[1].split(" agent recs")[0] if title else "")
    manifest = {
        "version": 1,
        "title": title[1].strip() if title else "Agent recs",
        "brand": brand,
        "agents": DEFAULT_AGENTS,
        "pages": pages,
        "copy": copy,
    }
    when = re.search(r"'question groups'\} \(([^)]{1,40})\)", html)
    if when:
        copy.setdefault("heads", {})["latest_when"] = when[1]
    data["MW"] = {"src": mentions.get("src", [])}
    out = {
        MANIFEST: json.dumps(manifest, ensure_ascii=False, indent=1) + "\n",
        f"{ROOT}/data.json": _dump(data),
    }
    for agent in DEFAULT_AGENTS:
        rows = mentions.get(agent["key"]) or []
        if not rows:
            continue
        parts = _parts(rows, part_bytes)
        for number, part in enumerate(parts, start=1):
            name = agent["key"] if len(parts) == 1 else f"{agent['key']}-{number}"
            body = {"agent": agent["key"], "rows": part}
            out[f"{ROOT}/mentions-to-win/{name}.json"] = _dump(body)
    return out
