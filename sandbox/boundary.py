"""The trusted side of a sandbox, shared by procedures and tasks and by every agent harness.

The controller runs as `user` and holds the run's grants. Everything the agent does runs as the
unprivileged worker, started through the root helper (sandbox_guard.py). This module prepares
the workspace for the worker, takes it back when the work ends, reads the run's context and
writes the few lines Tin reads from the controller's stdout.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import queue
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

GUARD = ["/usr/bin/sudo", "-n", "/opt/tin-lite/sandbox_guard.py"]
WORKSPACE = Path("/home/user/project")
# The project-state checkout. It is the working directory unless a repository snapshot
# occupies it, in which case the runner moves project state to /home/user/state.
STATE_DIR = Path(os.environ.get("TIN_PROCEDURE_STATE_DIR", str(WORKSPACE)))
# The worker's own folder, outside every checkout; Tin keeps only screenshots from it.
SCRATCH = Path("/home/tin-work/scratch")
# Removes what the repository's own .gitignore ignores, and nothing else.
CLEAN_IGNORED = "git clean -fdXq"
HEARTBEAT_SECONDS = 30
PROGRESS_MAX_CHARS = 1000
FREEZE_SECONDS = 120
VERIFY_SECONDS = 310
# sandbox_guard.py's exit statuses for a refusal, as the causes Tin records.
GUARD_REFUSALS = {
    81: "workspace_busy",
    82: "workspace_too_large",
    83: "workspace_unsafe",
    84: "verification_failed",
}


class RunFailed(RuntimeError):
    """A failure whose cause Tin knows. Only `code` leaves the sandbox: the server turns it into
    a sentence (codex_api.FAILURE_CAUSES), so no agent or provider text travels with it."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def guard(*action: str, **options: Any) -> subprocess.CompletedProcess:
    """Run one root helper action. With check=True, a refusal is raised as its own cause."""
    check = options.pop("check", True)
    completed = subprocess.run([*GUARD, *action], check=False, **options)  # noqa: S603
    if check and completed.returncode:
        code = GUARD_REFUSALS.get(completed.returncode)
        if code:
            raise RunFailed(code, f"the sandbox guard refused {action[0]}: {code}")
        raise RuntimeError(f"the sandbox guard failed on {action[0]}")
    return completed


def verify(command: str) -> None:
    """Run one declared check as the worker, never as the controller."""
    guard("verify", command, timeout=VERIFY_SECONDS)


def output_size(path: Path) -> int | None:
    """The size of a file the worker wrote, 0 when there is none, None when that is unknown.

    The worker's files and folders may be private to it, so the root helper looks.
    """
    try:
        found = guard("output-size", str(path), capture_output=True, text=True, timeout=30)
        return int(found.stdout)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return None


@contextlib.contextmanager
def workspace(*, clean: bool):
    """The workspace handed to the worker, and taken back however the work ended.

    `clean` first removes what the repository ignores. The agent may have installed the site's
    dependencies or built it to check its work; those files are never part of a pull request.
    Nothing reads the result, and no privileged Git command runs, until every worker process is
    gone (the freeze).
    """
    guard("prepare")
    finished = False
    try:
        yield
        finished = True
    finally:
        if clean:
            try:
                guard("verify", CLEAN_IGNORED, check=False, timeout=VERIFY_SECONDS)
            except Exception as exc:  # noqa: BLE001 — the freeze must still run, and decides
                print(f"ignored-file clean-up failed: {type(exc).__name__}", file=sys.stderr)
        try:
            guard("freeze", timeout=FREEZE_SECONDS)
        except Exception as exc:
            if finished:
                raise
            # The run already failed; that failure is the one to report. Tin freezes the
            # workspace again itself before it salvages anything.
            print(f"freeze also failed: {type(exc).__name__}: {str(exc)[:240]}", file=sys.stderr)


def collect_screenshots() -> None:
    """Screenshots the agent saved for the run's note; their absence is never a failure."""
    with contextlib.suppress(Exception):
        guard("collect-screenshots", check=False, timeout=60)


def load_context(name: str) -> dict[str, Any]:
    """The run's context: a file, or one base64 variable from callers that send it that way."""
    path = os.environ.get(f"{name}_PATH")
    raw = (
        Path(path).read_bytes()
        if path
        else base64.b64decode(os.environ[f"{name}_B64"], validate=True)
    )
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise RuntimeError("the run's context must be an object")
    return value


def progress(text: str) -> None:
    """Narration for the run's progress line; structured results never go this way.

    The switchboard redacts run secrets and bounds this again before storing it.
    """
    text = " ".join(text.split())
    if text and not text.startswith(("{", "[")):
        print(
            "TIN_CODEX_PROGRESS=" + json.dumps({"text": text[:PROGRESS_MAX_CHARS]}),
            flush=True,
        )


@contextlib.contextmanager
def heartbeat():
    stop = threading.Event()

    def beat() -> None:
        while not stop.wait(HEARTBEAT_SECONDS):
            print("TIN_PROCEDURE_HEARTBEAT=codex", flush=True)

    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=1)


def read_lines(stream: Any) -> queue.Queue[str | None]:
    """A process's output, line by line, then None when it ends."""
    lines: queue.Queue[str | None] = queue.Queue()

    def read() -> None:
        for line in stream:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=read, daemon=True).start()
    return lines


def write_private(path: Path, value: dict[str, Any]) -> None:
    """A settings file only the controller can write and the root helper accepts."""
    path.unlink(missing_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as handle:
        os.fchmod(handle.fileno(), 0o600)
        json.dump(value, handle)


def end(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


def report_failure(code: str) -> None:
    print("TIN_RUN_FAILURE=" + json.dumps({"code": code}), flush=True)


def controller(main, name: str) -> None:
    """Run a controller; a failure leaves its cause on stdout and a bounded line on stderr."""
    try:
        status = main()
    except Exception as exc:
        if isinstance(exc, RunFailed):
            report_failure(exc.code)
        print(f"{name} failed: {type(exc).__name__}: {str(exc)[:240]}", file=sys.stderr)
        raise SystemExit(1) from None
    raise SystemExit(status)
