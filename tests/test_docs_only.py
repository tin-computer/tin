"""The docs-only rule CI and deploy use to skip the suites and the deploy."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[1] / ".github" / "scripts" / "docs-only.sh"


def git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 — git on a scratch repository
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def docs_only(repo: Path, base: str, head: str) -> str:
    return subprocess.run(  # noqa: S603 — the repository's own script
        ["bash", str(SCRIPT), base, head],  # noqa: S607
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    git(tmp_path, "init", "-q")
    (tmp_path / "README.md").write_text("x\n")
    git(tmp_path, "add", "-A")
    git(tmp_path, "commit", "-qm", "base")
    return tmp_path


@pytest.mark.parametrize(
    ("paths", "expected"),
    [
        (["AGENTS.md"], "true"),
        (["docs/staging.md", "docs/notes/a.md", "CONTRIBUTING.md"], "true"),
        (["docs/workflows.md"], "false"),
        (["docs/diagram-studies/index.json"], "false"),
        (["workflow_packages/x/PROMPT.md"], "false"),
        (["src/tin_lite/a.md"], "false"),
        (["docs/staging.md", "src/tin_lite/a.py"], "false"),
        (["pyproject.toml"], "false"),
    ],
)
def test_only_prose_counts_as_docs(repo: Path, paths: list[str], expected: str) -> None:
    base = git(repo, "rev-parse", "HEAD")
    for path in paths:
        (repo / path).parent.mkdir(parents=True, exist_ok=True)
        (repo / path).write_text("changed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "change")
    assert docs_only(repo, base, "HEAD") == expected


def test_unknown_or_empty_comparisons_run_everything(repo: Path) -> None:
    head = git(repo, "rev-parse", "HEAD")
    assert docs_only(repo, head, head) == "false"
    assert docs_only(repo, "0" * 40, head) == "false"
