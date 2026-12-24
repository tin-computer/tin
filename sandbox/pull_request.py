#!/usr/bin/env python3
"""Pack a finished repository change as the manifest Tin opens a pull request from.

Runs as the controller after the freeze, when nothing can change the checkout any more.
"""

from __future__ import annotations

import base64
import json
import os
import re
import subprocess
from pathlib import Path, PurePosixPath
from typing import Any

import boundary
from boundary import RunFailed
from procedure_result import BODY_MAX, MESSAGE_MAX, SUMMARY_MAX, TITLE_MAX

SCREENSHOTS = Path("/home/user/.tin-lite/screenshots")
RESULT = Path("/home/user/.tin-lite/procedure-result.json")
PNG = b"\x89PNG\r\n\x1a\n"


def _git(*args: str) -> str:
    return subprocess.check_output(  # noqa: S603 — fixed Git commands on the frozen checkout
        ["/usr/bin/git", "-C", str(boundary.WORKSPACE), *args], text=True
    )


def changed_files(output: dict[str, Any], *, no_change: bool) -> list[dict[str, str]]:
    """The files the agent added or edited, within the procedure's declared limits."""
    if _git("diff", "--name-only", "--diff-filter=DR", "HEAD").strip():
        raise RunFailed("files_deleted", "The agent deleted or renamed repository files")
    changed = set(_git("diff", "--name-only", "--diff-filter=ACM", "HEAD").splitlines())
    changed.update(_git("ls-files", "--others", "--exclude-standard").splitlines())
    paths = sorted(path for path in changed if path)
    if no_change:
        if paths:
            raise RunFailed("unexpected_changes", "The agent said no change but changed files")
        return []
    if not paths:
        raise RunFailed("no_changes", "The agent changed no repository files")
    if len(paths) > output["max_files"]:
        raise RunFailed("too_many_files", "The agent changed too many repository files")
    files = []
    total = 0
    for value in paths:
        path = PurePosixPath(value)
        if (
            path.is_absolute()
            or any(part in {"", ".", ".."} for part in path.parts)
            or value.startswith(".github/workflows/")
            or value == ".gitmodules"
        ):
            raise RunFailed("protected_path", "The agent changed a protected repository path")
        try:
            raw = (boundary.WORKSPACE / path).read_bytes()
        except OSError as exc:
            raise RunFailed("unreadable_file", "The agent left an unreadable file") from exc
        total += len(raw)
        try:
            files.append({"path": value, "content": raw.decode("utf-8")})
        except UnicodeDecodeError:
            # A binary file (an image, a font) travels as base64.
            content = base64.b64encode(raw).decode("ascii")
            files.append({"path": value, "content": content, "encoding": "base64"})
    if total > output["max_bytes"]:
        raise RunFailed("output_too_large", "The repository changes exceed the byte limit")
    return files


def screenshots() -> list[dict[str, str]]:
    """Screenshots the agent took of its finished work, for the note Tin posts about it. Only
    small PNGs with plain names; anything else is left behind, never a reason to stop."""
    shots = []
    kept = 0
    try:
        for shot in sorted(SCREENSHOTS.glob("*.png"))[:12]:
            raw = shot.read_bytes()
            # Runaway guards: 5 MB a screenshot, 12 MB together.
            if (
                re.fullmatch(r"[a-z0-9][a-z0-9-]{0,48}\.png", shot.name)
                and raw.startswith(PNG)
                and len(raw) <= 5_000_000
                and kept + len(raw) <= 12_000_000
            ):
                kept += len(raw)
                content = base64.b64encode(raw).decode("ascii")
                shots.append({"name": shot.name, "content": content})
    except OSError:
        return []
    return shots


def manifest(context: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    output, workspace = context["output"], context["workspace"]
    judged = output.get("repair_policy") or output.get("allow_no_change")
    files = changed_files(output, no_change=judged and result.get("outcome") == "no_change")
    # procedure_result.stored wrote these: bounded, and never empty.
    value = {
        "repository": workspace["repository"],
        "default_branch": workspace["default_branch"],
        "head_sha": workspace["head_sha"],
        "title": result["title"][:TITLE_MAX],
        "body": result["body"][:BODY_MAX],
        "files": files,
        "verification": context.get("verification", {}).get("commands", []),
    }
    if shots := screenshots():
        value["screenshots"] = shots
    if notes := str(result.get("message") or "").strip():
        # The agent's own account of the run, for the receipt in the project's files.
        value["notes"] = notes[:MESSAGE_MAX]
    if summary := str(result.get("summary") or "").strip():
        # Kept beside the patch so a result Tin recovers from its checkpoint keeps it too.
        value["summary"] = summary[:SUMMARY_MAX]
    if judged:
        value["outcome"] = result.get("outcome")
    if output.get("repair_policy"):
        value["reason"] = result.get("reason")
    return value


def main() -> int:
    context = boundary.load_context("TIN_PROCEDURE_CONTEXT")
    value = manifest(context, json.loads(RESULT.read_text()))
    # A pull request's manifest always goes beside the repository, in the project-state checkout.
    destination = Path("/home/user/state") / os.environ["TIN_PROCEDURE_OUTPUT_PATH"]
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(value, separators=(",", ":")), encoding="utf-8")
    return 0


if __name__ == "__main__":
    boundary.controller(main, "pull request")
